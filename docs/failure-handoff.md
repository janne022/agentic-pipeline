---
doc_id: failure-handoff
kind: feature
title: "Failure handoff and retry policy (#151)"
status: current
covers:
  - src/agentic_pipeline/failure_handoff.py
  - src/agentic_pipeline/failure_policy.py
file_hashes:
  - bdb6aa08171b src/agentic_pipeline/failure_handoff.py
  - 71f4ba603af3 src/agentic_pipeline/failure_policy.py
fingerprint: sha256:b0642e110523bb7f8609ed8ed9ae9886b542cb8bdc58656c83340a088a34c105
---

# Failure handoff and retry policy (#151)

When an attempt fails, the controller records it and decides what happens
next. A fresh worker is given a bounded failure report, never a replayed
conversation. This is not crash replay: nothing here preserves or resumes
in-progress work after a crash (see `recover_interrupted_worker` for that).

Code: `src/agentic_pipeline/failure_handoff.py` (artifact, classifier, caps),
`src/agentic_pipeline/failure_policy.py` (ledger and routing),
`Controller.record_failed_attempt`, `plan_retry`, `resolve_failure_decision`,
`failure_attempts`.

## Artifact

`FailureHandoff` fields: `classification`, `action`, `head_sha`,
`contract_version` (the approved contract hash), `attempt`,
`source_repair_attempts_used`, `retry_budget`, `failing_ids` (sorted, capped),
`failing_ids_omitted`, `excerpt` (redacted, tail-truncated) and
`excerpt_truncated`. The whole JSON is at most `max_excerpt_bytes` (default
8192 bytes, minimum 4096). Credentials are redacted before truncation.

## Classification

Precedence: infrastructure, flaky, oracle, spec-ambiguity, product. The
evidence flags (`infrastructure_error`, `passed_on_rerun`, `oracle_invalid`,
`spec_ambiguous`) are supplied by the caller; the controller does not infer
them from output text. CI wait, quota timing and rate limits are
infrastructure and are never evidence of a product failure.

## Routing (owner decisions D5 and D6 of the #129 memo)

| Class | Decision | Budget | Model tier |
|---|---|---|---|
| infrastructure, flaky | `retry` | not consumed | unchanged, never escalated |
| oracle (test is wrong) | `test_correction_required` | not consumed | none until corrected |
| spec-ambiguity | `decision_required` | not consumed | no retry |
| product, streak < N | `retry` | consumed | default (`implement` stage) |
| product, N <= streak < N+E | `retry_strong` | consumed | strong, via `route_dispatch` override |
| product, streak >= N+E | `budget_exhausted` | consumed | none |

Defaults N=2 (`HandoffConfig.max_source_repair_attempts`, D5) and E=1
(`PolicyConfig.max_escalated_attempts`); both are configurable.

- The streak counts consecutive product failures on the same case: a later
  product failure on a disjoint set of failing ids restarts it. Infrastructure
  and flaky attempts neither count nor break it.
- `retry_strong` makes `plan_retry` ask the `DispatchRouter` for
  `run_override={"tier": "strong"}`. If that model is unavailable the router
  raises; there is no fallback to a cheaper model. D6 recommended recording an
  owner decision until per-stage routing (#145) existed; it exists now, so the
  escalation is a routed strong-tier retry, and exhaustion is the owner
  decision.
- `budget_exhausted` and `decision_required` set the milestone to
  `BLOCKED_EXTERNAL` and refuse leases (`failure_decision_open`). Only
  `resolve_failure_decision` (decider must not be a worker or the recorder; the
  name is not authenticated) requeues it and restarts
  the product budget. Earlier attempts stay in the ledger.
- `test_correction_required` refuses `acquire_lease` for the milestone, so an
  implementer cannot retry by rewriting the test. The oracle is cleared only
  by a still-valid, independently approved `request_test_correction` approved
  after the failure was recorded, whose case ids include every failing case id (a correction naming no cases covers nothing).
  "After" is journal order, not the clock: the attempt stores the journal position it was recorded at, and the
  correction's `TEST_CORRECTION_APPROVED` event must come later. A correction without that event (approved before
  #366) does not clear such an attempt; request and approve a new one. Attempts recorded before the position was
  stored still compare `approved_at` with their time stamp, so an upgrade changes no answer (#860). Restart running
  controller processes after that upgrade: one that still runs the old code records no position, so its new attempts
  are compared by time stamps too, and after the clock went back an old correction can clear them. Every unresolved oracle or owner decision must be cleared; a later retryable attempt never hides an earlier one, and owner resolution does not clear an oracle failure. Rewritten
  protected tests are also refused at verification (`protected_set_weakened`).
  The protected set includes `.feature` files (`feature_modified`): any edit to
  an existing `.feature` file in a belt worktree is refused as
  `protected_set_weakened` until a test correction is approved, whitespace-only
  edits included (there is no whitespace exemption). New `.feature` files are allowed.

## Ledger

Every failed attempt is a row in `failure_attempts` (classification, decision,
whether it consumed budget, streak, head, contract hash, the full artifact,
recorder, time). Rows are not rewritten; owner resolution only sets
`resolved_*` and `budget_reset`. Recording takes an idempotency key, so a
replay does not add an attempt.

## Resume context

`plan_retry` returns `context` = the latest artifact plus summaries of prior
attempts (attempt, classification, decision, whether it consumed budget, head
prefix, at most 5 failing ids), newest kept, limited to `max_excerpt_bytes` of
JSON, with `prior_attempts_omitted` counting dropped ones. There is no
transcript field.

Example for a worker starting attempt 3 after two product failures
(`action: "escalate"`, route requests the strong tier):

```json
{
  "action": "retry_strong",
  "attempt": 2,
  "classification": "product",
  "retry": true,
  "context": {
    "handoff": {
      "classification": "product",
      "action": "escalate",
      "head_sha": "3f9c2b7d1e4a (full 40-hex sha in practice)",
      "contract_version": "c0ffee1234567890",
      "attempt": 2,
      "source_repair_attempts_used": 2,
      "retry_budget": 2,
      "failing_ids": ["checkout;rejects-expired-card"],
      "failing_ids_omitted": 0,
      "excerpt": "FAILED tests/test_checkout.py::test_rejects_expired_card\nAssertionError: expected 402, got 200",
      "excerpt_truncated": false
    },
    "prior_attempts": [
      {"attempt": 1, "classification": "product", "decision": "retry", "consumed_budget": true,
       "head_sha": "9a8b7c6d5e4f", "failing_ids": ["checkout;rejects-expired-card"], "failing_ids_omitted": 0}
    ],
    "prior_attempts_omitted": 0
  },
  "route": {"stage": "implement", "role": "backend-worker", "requested_tier": "strong"}
}
```

(`route` is abbreviated; the real record also carries provider, model, layer
and rationale.)

## Limits

- No automatic replay or work preservation after a crash.
- Classification flags come from the caller; wrong flags mean wrong routing.
- Actor names are not authenticated.
- The controller records, decides and returns a dispatch plan; launching the
  worker with that plan is the caller's job.
