---
name: testing-integration
description: "Use when testing integration obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-integration/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing integration

## Applicability
DB/API, persistence, adapter or concurrency surfaces.

## Repository tooling and fixtures
Use owned disposable *_test or *_ci PostgreSQL fixtures. Reach the fixture only through its own isolated connection, for example `docker exec` with psql inside a container with no network; do not inherit DATABASE_URL.

## Assertion strength and negative paths
Persist through the application boundary, independently query committed state, and verify two-tenant read AND mutation denial with the nonowner NOBYPASSRLS role.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
No SQLite/mock labeled PostgreSQL; no superuser-only authorization assertions; no reset of shared DBs or of any database server the run did not start.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
