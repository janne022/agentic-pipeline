# Ticket 676-layer-cases: Verification layers run the contract's own cases; refuse a demanded layer without cases

issue: #676
branch: claude/676-layer-cases

## Goal
A milestone's verification layers run the contract's own cases. A layer that the risk or surfaces demand but that the contract gives no case is refused when the contract is approved, not halfway through a run (#676).

Live run 2 (feature issue-651-run2) stopped after three attempts. M1 had surfaces ["domain"], coverage only in unit, and no `risk` field. `risk` defaults to "high" (`_controller_base.py:360`, `_controller_features.py:349`, `testing_contracts.py:300`). `resolve_strategy` (`testing_contracts.py:359-414`) then adds the `security` layer. That layer always runs `acceptance_executor --db` with `DB_CASE`: a case from the pipeline's own P1 harness that needs PostgreSQL and has nothing to do with the target. The same holds for `integration` (surfaces db/api/auth/controller; `controller` is the default surface) and for `bdd-acceptance` with `HARNESS_CASE`.

## Requirements
1. Keep `risk` defaulting to "high": that is the fail-closed default, and this ticket does not change it.
2. For every layer that `resolve_strategy` demands (risk, surfaces, visible behaviour, invariants), the check runs the contract's coverage cases declared in that layer. Run them the way contract cases already run, through the `apipe_cases` plugin from #660 (`case_layers`, `case_pytest_node`). Find the code that turns strategy checks into verification commands and change it there.
3. `DB_CASE` and `HARNESS_CASE` run only when the contract's coverage lists them, as the pipeline's own contracts in `contracts/pipeline-v2-p*.yaml` do.
4. `approve-contract` refuses a contract in which a milestone's demanded layer has no case of that milestone in that layer. The error code is named (for example `layer_without_cases`), and the message names the milestone, the layer and why it is demanded (risk high, surface X, invariant Y). It tells the author to add a case in that layer or to change `risk`/`surfaces` deliberately. `apipe spec lint` reports the same finding before approval.
5. The pipeline's own contracts under `contracts/` still validate and approve. If test fixtures relied on the old behaviour, update them and list each one in the PR body with the reason.
6. `docs/writing-requirements.md` and `docs/trial-runbook.md` say how risk, surfaces and invariants choose layers, and that each demanded layer needs a case.

## Acceptance
- [ ] Test through the real `Controller`: a contract shaped like run 2 (surfaces ["domain"], no risk field, unit coverage only) is refused at `approve-contract` with the named code, and the message names `security` and "risk high".
- [ ] Test: the same contract with one case in `security` coverage approves. Its verification runs that case through `apipe_cases` in that layer, and never `DB_CASE`.
- [ ] Test: the same contract with `"risk": "low"` approves, and its verification runs only the unit layer and the contract's cases.
- [ ] Test: `apipe spec lint` reports the missing-layer finding for the run-2 shape.
- [ ] Test: a contract under `contracts/` that lists `DB_CASE` still resolves to it.
- [ ] The tests from #663 and #666 (tests/v2/test_belt_real_e2e.py, tests/v2/test_belt_supervised_run.py) pass, with any fixture change listed.

## Out of scope
The failure classification and retry behaviour (#677, done in parallel: do not edit `failure_handoff.py`, `failure_policy.py` or `belt.py`); the contract hash (#674); the risk default.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
