---
name: testing-visual-regression
description: "Use when testing visual-regression obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-visual-regression/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing visual-regression

## Applicability
User-visible geometry, typography, themes, responsive layout.

## Repository tooling and fixtures
Capture actual served desktop/mobile renderings; resolve reviewed baselines by hash and record browser/font/viewport. Require accountable independent aesthetic review where applicable.

## Assertion strength and negative paths
Compare intended stable geometry/images and review actual before/after differences. Broken-layout negative control must fail. No reviewed baseline means NOT_MEASURED and a required visual gate remains open.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
Never autoaccept new screenshots or equate a screenshot directory with a measured comparison or genuine independent design verdict.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
