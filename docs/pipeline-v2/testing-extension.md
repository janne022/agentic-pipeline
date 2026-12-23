---
doc_id: pipeline-v2-testing-extension
kind: reference
title: "Mandatory quality-engineering extension"
status: current
covers:
  - skills/testing-foundations/SKILL.md
file_hashes:
  - 80f414df3a62 skills/testing-foundations/SKILL.md
fingerprint: sha256:a00e9e4d07d5c8e7808a5dcaa6ca74ea50c22f371914ef42027688465e16f641
---

# Mandatory quality-engineering extension

Authority: janne's implementation request accompanying `rfc.md`. This is additive, not a reduction of RFC Section 18. Section 22 is the execution brief; Section 18 is the program completion contract.

The pipeline redesign must introduce a comprehensive quality-engineering architecture with explicitly separated unit, integration, browser E2E, BDD acceptance, accessibility, visual regression and security testing responsibilities.

Create or refine dedicated testing skills for each layer, sharing a common testing-foundations contract. Each skill must prescribe when it applies, correct repository-specific tooling and fixtures, valid assertion patterns, isolation and cleanup requirements, negative-path expectations, required evidence, prohibited shortcuts and deterministic completion gates.

Executable Gherkin is the acceptance specification and orchestration layer, not a substitute for all other tests. Bind scenarios to the appropriate real testing layer using Cucumber or an equivalent BDD runner. Reject undefined, pending, skipped or nonasserting required scenarios.

The planner must generate a milestone-specific test strategy and load the relevant skills based on changed surfaces, security risk, architecture and user-visible behavior. Workers must implement and execute the required tests during their own milestones, not defer routine coverage to the final QA stage.

The controller must independently validate test execution and evidence. A unit-test pass may not satisfy an integration-test requirement; a mocked database may not satisfy a real PostgreSQL/RLS requirement; a frontend-only preview may not satisfy a real-served browser E2E requirement; synthetic OAuth may not be represented as live external-service evidence.

The redesign must support adversarial validation using intentionally weak tests, missing assertions, skipped scenarios, incorrect fixtures, false-green browser evidence, broken authorization and incomplete acceptance implementations. These cases must fail at the correct pipeline gate.

Testing skills are enforceable quality contracts, not optional documentation. Their effectiveness must be demonstrated through the new pipeline's own automated integration and fault-injection tests.
