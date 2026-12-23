---
doc_id: model-routing
kind: feature
title: "Model routing at dispatch"
status: current
covers:
  - src/agentic_pipeline/model_routing.py
  - src/agentic_pipeline/routing_cli.py
file_hashes:
  - 5905662ebbd8 src/agentic_pipeline/model_routing.py
  - 93553affc1e8 src/agentic_pipeline/routing_cli.py
fingerprint: sha256:58e92f307418de403891d8f7c979a92c0b1231a7e9ef052d0cbd77a66050c723
---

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

## Default tiers

The shipped (global) layer maps each stage to a tier. Which provider and model a tier
means is set in `.apipe/model-policy.json`; until then it is unconfigured and routing
refuses with `model_unconfigured`.

| stage | tier |
| --- | --- |
| `plan` | `strong` |
| `implement` | `standard` |
| `review` | `strong` |
| `research` | `cheap` |

## Per-harness overrides

A `harnesses.<name>` section may hold `routes` (stage or `stage:role` to tier) and
`tiers` (tier to provider/model). It wins over the project layer for that harness only.
Each example below is a complete policy and is validated by a test.

Claude: review runs on the cheap tier.

```json
{
  "schema_version": 1,
  "tiers": {
    "strong": {"provider": "anthropic", "model": "model-a"},
    "standard": {"provider": "anthropic", "model": "model-b"},
    "cheap": {"provider": "anthropic", "model": "model-c"}
  },
  "allowlist": {
    "provider": "anthropic",
    "allowed_providers": ["anthropic"],
    "allowed_models": ["model-a", "model-b", "model-c"],
    "tier_defaults": {"standard": "model-b"}
  },
  "harnesses": {"claude": {"routes": {"review": "cheap"}}}
}
```

Codex: implementation moves to the strong tier.

```json
{
  "schema_version": 1,
  "tiers": {
    "strong": {"provider": "openai-codex", "model": "model-a"},
    "standard": {"provider": "openai-codex", "model": "model-b"},
    "cheap": {"provider": "openai-codex", "model": "model-c"}
  },
  "allowlist": {
    "provider": "openai-codex",
    "allowed_providers": ["openai-codex"],
    "allowed_models": ["model-a", "model-b", "model-c"],
    "tier_defaults": {"standard": "model-b"}
  },
  "harnesses": {"codex": {"routes": {"implement": "strong"}}}
}
```

OpenCode: the standard tier is bound to a different provider and model for this harness.

```json
{
  "schema_version": 1,
  "tiers": {
    "strong": {"provider": "anthropic", "model": "model-a"},
    "standard": {"provider": "anthropic", "model": "model-b"},
    "cheap": {"provider": "anthropic", "model": "model-c"}
  },
  "allowlist": {
    "provider": "anthropic",
    "allowed_providers": ["anthropic", "openrouter"],
    "allowed_models": ["model-a", "model-b", "model-c", "model-d"],
    "tier_defaults": {"standard": "model-b"}
  },
  "harnesses": {
    "opencode": {"tiers": {"standard": {"provider": "openrouter", "model": "model-d"}}}
  }
}
```

## Changing routing without code

Edit `.apipe/model-policy.json` (reviewed like other config): set a tier's provider and
model, add a `routes` entry, or add a `harnesses.<name>` section. The model must be in
`allowlist.allowed_models`. Nothing in `src/` changes.

## `apipe routing show`

```
apipe routing show [--repo .] [--harness H] [--stage S] [--role R] [--json]
```

Read-only and offline. It prints one row per stage plus one per `stage:role` route, each
resolved by `resolve_route`: stage, role, tier, provider, model, `route_layer`,
`binding_layer`. `--stage`, `--role` and `--harness` narrow it. Exit 0 when all rows
resolve; 1 when a row has a typed routing error (shown as its code) or a filter names an
unknown stage, role or harness; 2 when the policy root is untrusted or the policy is
missing or invalid (the reason goes to stderr, there is no default policy).

`STAGES` and `ROLES` in `model_routing.py` are tied to `agent_roles_data/manifest.json`
by a test. Milestone-risk routing (`resolve_milestone_routing`) is unchanged.
