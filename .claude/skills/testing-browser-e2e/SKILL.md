---
name: testing-browser-e2e
description: "Use when testing browser-e2e obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-browser-e2e/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing browser-e2e

## Applicability
Visible behavior, canonical serving routes, backend/UI integration.

## Repository tooling and fixtures
Use the single Cucumber runner with Playwright driver. Open the actual backend URL, verify run-specific response identity and canonical route marker.

## Assertion strength and negative paths
Submit with real browser controls; query persistence independently. Measure actual innerWidth at 1440 and 390; capture DOM/AX, screenshot and trace. Negative control shadows the route.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
A frontend preview, HTTP-only smoke, screenshot existence, or synthetic auth cannot certify real served product/live OAuth.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
