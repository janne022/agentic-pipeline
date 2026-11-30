---
name: testing-concurrency
description: "Use when testing concurrency testing. Enforce measured evidence."
---
<!-- Generated from skills/testing-concurrency/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing concurrency testing

## Applicability
Invariants about simultaneous actors: leases, fencing, optimistic revisions and duplicate delivery.

## Repository tooling and fixtures
Drive two or more real actors against one owned store with controlled interleavings (barriers, injected delays), not sleeps.

## Assertion strength and negative paths
Assert exactly one winner, no lost update and a refused stale actor. Removing the guard in a disposable negative control must make the same oracle fail.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected case IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts, plus the invariant ids that demanded this layer. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority.

## Forbidden shortcuts
No production resources, sleeps standing in for synchronization, swallowed errors, forged independent receipts, self-approved oracle changes, or a weaker layer substituted for this one.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality.
