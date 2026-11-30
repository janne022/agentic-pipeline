---
name: testing-recovery
description: "Use when testing recovery testing. Enforce measured evidence."
---
<!-- Generated from skills/testing-recovery/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing recovery testing

## Applicability
Invariants about crash, restart, timeout and resume: no loss, no duplicate effect, state reconstructible from the journal.

## Repository tooling and fixtures
Kill or interrupt an owned process at named points and restart against the same owned store.

## Assertion strength and negative paths
Assert state after restart equals the declared recoverable state and replay is idempotent. Skipping the recovery step in a negative control must fail the oracle.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected case IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts, plus the invariant ids that demanded this layer. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority.

## Forbidden shortcuts
No production resources, sleeps standing in for synchronization, swallowed errors, forged independent receipts, self-approved oracle changes, or a weaker layer substituted for this one.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality.
