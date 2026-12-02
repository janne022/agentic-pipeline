# Ticket 362-layer-executor: Markers and an executor for the invariant-driven layers

issue: #362
branch: claude/362-layer-executor

## Goal
`resolve_strategy` can require the layers property-based, concurrency, recovery, model-checking and infrastructure-experiment. Their command is `uv run pytest tests -q -m <layer>` (`testing_contracts.py` ~337), but no such marker is registered and nothing executes the layers. A required layer that runs no test must be a failure, not a pass.

## Requirements
1. Register the five markers from one source: `INVARIANT_LAYERS`. Either `tests/conftest.py` reads it in `pytest_configure`, or `pyproject.toml` lists them and a test keeps both equal. `real_spec_verification` stays.
2. `acceptance_executor.py` gets `execute_layer(root, layer, command_argv, output, *, timeout) -> dict`. It refuses a layer outside `INVARIANT_LAYERS`, and an argv that is not the trusted one `testing_contracts` derives for that layer: never run caller-supplied commands. It runs without a shell in `root` and writes a JUnit report into `output`.
3. The result is read from the JUnit report and the exit code, not from console text. Evidence holds: layer, argv, exit code, the counts collected, passed, failed, errors and skipped, the report's sha256, and the source SHA, in the style of the existing receipts in that module.
4. Failure is a typed refusal, as elsewhere in the module: pytest exit 5 or zero collected tests -> `LAYER_COLLECTED_NO_TESTS`; all tests skipped -> `LAYER_ALL_SKIPPED`; nonzero exit -> `LAYER_FAILED`; missing or unparsable report -> `LAYER_REPORT_INVALID`; timeout -> `LAYER_TIMEOUT`. The evidence is written before the refusal is raised.
5. Read how the existing `bdd-acceptance` result reaches the controller. Offer the same kind of entry point for the layers, but leave the controller alone: passing invariants into its `resolve_strategy` call is #275.
6. `verify_staged_skills` covers the skills of the five layers as well: `testing-property-based`, `testing-concurrency`, `testing-recovery`, `testing-model-checking` and `testing-infrastructure-experiment` (all under `skills/`). First check that `scripts/sync-skills.sh` installs them; if not, extend it the way it handles the others.

## Acceptance
- [ ] Tests with a tiny pytest project in a tmp dir: a passing `concurrency` test gives evidence with the right counts and argv holding `-m concurrency`; zero collected, all skipped, a failing test, a timeout and an untrusted argv each give their typed refusal.
- [ ] A test runs `pytest --strict-markers` on a file that uses all five markers, and it passes.
- [ ] `pytest tests/v2` and every `tests/test_acceptance*.py` pass, and so do the tests that cover `verify_staged_skills` and `sync-skills.sh`.

## Files
- src/agentic_pipeline/acceptance_executor.py, tests/conftest.py or pyproject.toml, scripts/sync-skills.sh if needed, tests

## Out of scope
The controller and belt; writing real property or concurrency tests for this repo.

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
