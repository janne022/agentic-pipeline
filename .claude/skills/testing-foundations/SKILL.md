---
name: testing-foundations
description: "Use when testing foundations obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-foundations/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing foundations

## Applicability
Every changed behavior; all layer skills inherit this contract.

## Repository tooling and fixtures
Resolve commands from the repository manifest and installed tool versions; read candidate skills, not live profile copies. Pin the source, feature, harness, fixture, runner and skill digests before execution.

## Assertion strength and negative paths
Run a real missing-behavior RED or negative control; verify the relevant regression suite. Every required case must be selected, defined, executed and asserting.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
No green-by-summary, worker-supplied verified flag, zero selection, skipped mandatory cases, weakened tests, secrets in artifacts, or unapproved baseline updates.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
