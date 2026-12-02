# Ticket 359-opencode-router: Wire DispatchRouter into the OpenCode adapter

issue: #359
branch: claude/359-opencode-router

## Goal
Only the Codex and Claude adapters take a `router`. Give the OpenCode adapter the same, and stop an unexpected router exception from escaping any adapter's `start()` untyped.

## Requirements
1. `OpenCodeAdapter.__init__` takes `router: Any = None`. Add `_route(task, role)` like `CodexAdapter._route`: stage `review` for the reviewer role, else `implement`; `task.get("agent_role")` and `task.get("routing_override")` passed through; `RoutingCeilingReached` -> category `CHECKPOINT`, other `RoutingError` -> `CONFIG_ERROR`, both with `exc.code`. None when there is no router.
2. `start()` calls it after the argument checks and before `_require_client()`, so a refusal makes no native request. A routed run sends `providerID`/`modelID` from `resolved_provider`/`resolved_model`; it never falls back to `self.model`. Without a router nothing changes.
3. The routing record goes into the run record as `routing` and into the receipt, the way `codex_adapter.py` (~line 588) does. Check how the OpenCode receipt digest is built so the added field is bound and older receipts still validate.
4. In the Codex, Claude and OpenCode adapters, any other `Exception` from the router becomes the adapter's typed error: code `routing_failed`, category `CONFIG_ERROR`, chained with `from exc`. The diagnostic names the exception type only, not its message (it could hold provider text).
5. `native_adapter.py` is the Kanban board adapter: it has no `start()` and dispatches no model, so it takes no router. Do not add one. Say so in `docs/model-routing.md`.
6. `docs/model-routing.md`: OpenCode and `routing_failed` in the dispatch section and refusal table, and that `resolve_route` refuses unknown harness names.

## Acceptance
- [ ] `pytest tests/test_opencode_adapter.py tests/test_codex_adapter.py tests/test_claude_adapter.py tests/conformance tests/v2/test_dispatch_routing.py` passes.
- [ ] New tests: the routed model is in the OpenCode prompt request and in the receipt; an unavailable model is refused with `model_unavailable` and no request reaches the fake server; a router raising `RuntimeError("secret text")` gives `routing_failed`/`CONFIG_ERROR` in all three adapters and the diagnostic lacks "secret text"; without a router the prompt payload is unchanged.

## Files
- src/agentic_pipeline/opencode_adapter.py (`__init__` ~466, `start` ~647), codex_adapter.py (`_route` ~455), claude_adapter.py (`_route` ~270)
- docs/model-routing.md (only the dispatch and refusal sections)
- tests of the three adapters

## Out of scope
`model_routing.py`; live provider runs; `apipe routing show` (separate PR).

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
