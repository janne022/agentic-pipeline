---
name: testing-model-checking
description: "Use when testing model checking. Enforce measured evidence."
---
<!-- Generated from skills/testing-model-checking/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing model checking

## Applicability
Invariants over a state machine or protocol where exhaustive bounded exploration beats sampled tests.

## Repository tooling and fixtures
Check the committed model with the pinned checker and an explicit bound; record the model hash and the bound.

## Assertion strength and negative paths
Assert the invariant holds for every reachable state within the bound. A mutated transition in a negative control must produce a counterexample trace.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected case IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts, plus the invariant ids that demanded this layer. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority.

## Forbidden shortcuts
No production resources, sleeps standing in for synchronization, swallowed errors, forged independent receipts, self-approved oracle changes, or a weaker layer substituted for this one.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality.
