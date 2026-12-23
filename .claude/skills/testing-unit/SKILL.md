---
name: testing-unit
description: "Use when testing unit obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-unit/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing unit

## Applicability
Pure/domain/helper changes and every milestone.

## Repository tooling and fixtures
Use the repository's existing suite and its declared runner; take the command from its manifest (`gates:` in `.apipe/pipeline.yaml`) or its own project files.

## Assertion strength and negative paths
Assert exact values and exception/refusal behavior. Test boundaries and malformed inputs; mutation must change an asserted outcome.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
Mock behavior is unit evidence only, never PostgreSQL, RLS, served-browser or external-service evidence.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
