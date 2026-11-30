---
name: testing-accessibility
description: "Use when testing accessibility obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-accessibility/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing accessibility

## Applicability
Visible controls, forms, focus, errors and responsive behavior.

## Repository tooling and fixtures
Use real browser AX/ARIA snapshots, role/name locators and keyboard journeys. Record tooling and explicit coverage limits; no new audit dependency without owner approval.

## Assertion strength and negative paths
Assert accessible labels, reachable keyboard flow, error announcements/focus and geometry; remove labels or break focus as negative controls. Full WCAG is NOT_MEASURED unless actually audited.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
DOM existence or an AX artifact alone is not accessibility approval; unavailable axe/full audit is NOT_MEASURED, not pass.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
