---
name: testing-security
description: "Use when testing security obligations. Enforce measured evidence."
---
<!-- Generated from skills/testing-security/SKILL.md by scripts/sync_claude_skills.py; edit the source and re-run. -->

# Testing security

## Applicability
Auth/tenancy, RLS, private data, evidence/policy boundaries and high risk.

## Repository tooling and fixtures
Use two owned tenants, a least-privileged nonowner role and the real app boundary. Synthetic auth is explicitly scoped; live provider proof requires real authorized transport.

## Assertion strength and negative paths
Assert denial and unchanged private state. Deliberately disable RLS in the disposable negative control and require the same oracle to fail. Reject production-like names before writes.

## Isolation and cleanup
Allocate unique run-owned resources, validate fixture identity before writes, and clean only owned child processes/containers. Preserve unrelated listeners and sentinel data. Teardown runs even after assertion failure; retain failure receipts and test forced interruption separately. Never kill a process solely because it owns a desired port.

## Required evidence
Retain actual command argv, exit, selected IDs/counts/statuses, full source SHA and clean status, contract/harness/fixture/runner/skill hashes, run identity and content-addressed artifacts. Executor must rerun approved commands and read artifact bytes independently; caller declarations are not authority. Synthetic auth is labeled synthetic-session. Publish redacted manifests, not secrets or sessions.

## Forbidden shortcuts
No production credentials, shared fixture resets, swallowed denial errors, forged independent receipts, self-approved oracle changes, or synthetic OAuth labeled live.

## Deterministic gate
Use agentic_pipeline.testing_contracts to validate strategy, exact layer/environment and required case coverage. acceptance_executor independently executes Cucumber, checks report and assertion/fixture artifacts, verifies frozen harness and negative controls. Missing assertions, mismatched digests, weak substituted environments, missing required evidence or NOT_MEASURED required checks refuse acceptance. A declaration/hash alone does not prove test quality. Preserve all current milestone obligations; final QA does not replace milestone execution.
