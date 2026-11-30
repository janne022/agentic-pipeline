---
name: testing-property-based
description: "Use when testing property-based testing. Enforce measured evidence."
---
<!-- Generated from skills/testing-property-based/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing property-based testing

## Applicability
Invariants verified by generated inputs: idempotency, round-trips, ordering and algebraic laws.

## Repository tooling and fixtures
Use the repository property library with a pinned seed and recorded example count; pure functions or an owned fixture only.

## Assertion strength and negative paths
Assert the law over generated inputs and keep shrunk counterexamples as regression cases. A deliberately broken implementation must falsify the property.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected case IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts, plus the invariant ids that demanded this layer. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority.

## Forbidden shortcuts
No production resources, sleeps standing in for synchronization, swallowed errors, forged independent receipts, self-approved oracle changes, or a weaker layer substituted for this one.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality.
