# Model routing at dispatch

Status: offline only. No provider is contacted; nothing here probes a live model (#145).

## Policy

`.apipe/model-policy.json` (CODEOWNERS) holds the tiers (`strong`, `standard`, `cheap`),
the allowlist, optional `routes`, `harnesses` and `ceilings`. A per-call allowlist or
ceiling may only narrow it. Precedence for the tier of a stage/role:
run override, harness, project, global (shipped defaults). The winning layer is recorded.

`ceilings` keys: `max_tokens`, `max_seconds`, `max_runs` (positive numbers).

## How dispatch resolves

`CodexAdapter(router=DispatchRouter(policy, availability, harness="codex", usage=...))`
resolves the model inside `start()`, before any native request. The stage is `review`
for the reviewer role and `implement` otherwise; `task["agent_role"]` selects a
`stage:role` route and `task["routing_override"]` is the run layer. Without a router
the adapter behaves as before.

`ClaudeAdapter` and `OpenCodeAdapter` take the same `router=` argument. A routed OpenCode
run sends `providerID`/`modelID` from `resolved_provider`/`resolved_model` and never falls
back to the adapter's `model`. `resolve_route` refuses harness names that are neither
known nor in the policy's `harnesses` (`unknown_harness`).
`native_adapter.py` is the Kanban board adapter: it has no `start()` and dispatches no
model, so it takes no router.

`availability` is a callable `(provider, model) -> bool` supplied by the caller, for
example `StaticAvailability({"openai-codex": ["gpt-6-luna"]})`. Anything other than
`True`, including an exception, means unavailable.

## Refusals (typed, never a fallback)

| code | meaning |
| --- | --- |
| `unknown_stage`, `unknown_role`, `unknown_harness` | not in the manifest roles / known harnesses / policy harnesses |
| `unknown_tier` | tier not valid, including `run_override={"tier": None}` |
| `model_unconfigured` | tier has no provider/model yet |
| `provider_not_allowed`, `unknown_model` | outside the (narrowed) allowlist |
| `model_unavailable` | the availability check said no; there is no downgrade to another model |
| `routing_ceiling_reached` | a ceiling is hit: a checkpoint (`CHECKPOINT` category in the adapter), not completion |
| `routing_failed` | the router raised something else; category `CONFIG_ERROR`, the diagnostic names only the exception type, not its message |

A configured ceiling with a missing usage counter is refused. A ceiling is hit when
usage is greater than or equal to the limit.

## Receipt and journal

The routing record is returned from `start()` as `routing`, copied into the run
receipt, and journaled by `Controller.record_dispatch_routing` as a
`MODEL_DISPATCH_ROUTED` event (`details.routing`). Fields: `stage`, `role`, `harness`,
`requested_tier`, `requested_model`, `resolved_provider`, `resolved_model`,
`policy_layer` (layer that chose the tier), `binding_layer`, `rationale`, `ceilings`,
`usage`, `actual_model_observed` (always `false` until an owner-run live check).

`STAGES` and `ROLES` in `model_routing.py` are tied to `agent_roles_data/manifest.json`
by a test. Milestone-risk routing (`resolve_milestone_routing`) is unchanged.
