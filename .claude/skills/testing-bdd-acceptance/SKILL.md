---
name: testing-bdd-acceptance
description: "Use when testing bdd-acceptance obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-bdd-acceptance/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing bdd-acceptance

## Applicability
Feature acceptance and every approved behavioral requirement.

## Repository tooling and fixtures
Use the repository's declared acceptance command with the frozen selection; actual Cucumber JSON is normalized by acceptance_reports, never synthesized from pytest or another unit runner.

## Assertion strength and negative paths
Outcome steps require runtime assertions; run behavior-removal and authorization negative controls. Compare selected IDs against mandatory IDs, not just runner exit.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
Undefined/pending/skipped/no-op/empty/tag-excluded cases fail. A counted true==true assertion needs negative controls; static keyword matching is not proof.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
