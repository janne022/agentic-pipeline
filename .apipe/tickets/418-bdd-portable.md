# Ticket 418-bdd-portable: BDD: portable bdd-acceptance runner, feature-edit flag, undefined/pending fail

issue: #418
branch: claude/418-bdd-portable

## Goal
Make the `bdd-acceptance` layer portable (#418 requirements 5 and 6, acceptance items 1-3): a target repo with `bdd` on gets a check whose runner argv and feature paths come from its manifest, edits to `.feature` files are flagged as weakening, and undefined or pending steps fail the gate.

## Requirements
1. Read how the manifest conventions carry `bdd` / `bdd_runner` (src/agentic_pipeline/conventions_schema.py, from #536) and how `testing_contracts.py` builds checks (`default_layer_argv`, the `environments` map with `'bdd-acceptance': 'cucumber'`, `HARNESS_CASE`). When the target manifest declares a BDD runner, the `bdd-acceptance` check's `command_argv` (and feature paths, if the schema has them) come from the manifest; this repo's own harness stays the default when nothing is declared, so this repo's behaviour is unchanged.
2. Weakening detector: find the detector that flags protected-file edits (protected_set.py lists `.feature`); add a test that a worker diff editing a `.feature` file is flagged. If it is already flagged, the test just pins it.
3. Undefined/pending: find where the bdd-acceptance result is judged (acceptance_executor.py or the oracle that reads runner output). Undefined, pending, skipped and tag-excluded scenarios must fail the gate. Add tests with runner output fixtures for an undefined step and a pending step, each failing. If the executor already fails them, pin it with the tests.
4. Leave the role text alone: acceptance item 4 needs the owner's render of the role files.
5. Tests first.

## Acceptance
- [ ] A fixture target repo with `bdd` on gets a `bdd-acceptance` check whose argv comes from its manifest, not from `tests/v2` (test).
- [ ] A worker diff that edits a `.feature` file is flagged by the weakening detector (test).
- [ ] An undefined step and a pending step each fail the gate (tests).
- [ ] `wsl_pytest tests/v2 -k "testing_contracts or bdd or acceptance or protected"` passes (state counts).

## Files
- src/agentic_pipeline/testing_contracts.py
- the acceptance executor / oracle module
- tests/v2/...

## Out of scope
Role text (acceptance item 4), default-on policy, install guidance.

## Decisions
- Run the decision-citation gate and cite what it names.
