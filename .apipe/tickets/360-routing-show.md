# Ticket 360-routing-show: apipe routing show, per-harness docs and a fixture

issue: #360
branch: claude/360-routing-show

## Goal
There is no CLI read of the effective model policy. Add `apipe routing show`, per-harness docs, and a recorded fixture where planning and implementation resolve to different models.

## Requirements
1. New module `src/agentic_pipeline/routing_cli.py`; `cli.py` only adds the subparser and one dispatch branch. `apipe routing show [--repo .] [--harness H] [--stage S] [--role R] [--json]`.
2. Read-only and offline. Policy root comes from `model_routing.policy_root(repo)` and is loaded with `load_model_policy`. When the root is untrusted or the policy is missing or invalid, print the reason on stderr and exit 2; never fall back to a default silently.
3. With no filters, one row per stage in `STAGES` for the stage alone, plus one per `stage:role` key in the effective routes (shipped, project, and the harness's). `--stage`/`--role` narrow to one resolution. Each row: stage, role, tier, provider, model, route_layer, binding_layer, all taken from `resolve_route` (no second resolver).
4. A typed `RoutingError` on an unfiltered listing is shown in its row as the error code and the listing still prints; the exit code is then 1. With an explicit `--stage`/`--role`/`--harness` that is unknown, print the typed code and exit 1.
5. Feature registry: add `cli:routing show` to `REGISTRY` in `features.py` (sorted), then run `uv run apipe features readme --write` to regenerate the README list. Never edit that list by hand.
6. `docs/model-routing.md`: add the default tier table, one override example each for claude, codex and opencode (harness sections of the policy), how to change routing without editing code, and the new command. Keep existing sections.
7. Fixture policy `tests/fixtures/model-policy-plan-vs-implement.json`, valid under `validate_model_policy`, where `plan` and `implement` resolve to different models.

## Acceptance
- [ ] `pytest tests/v2/test_model_routing.py tests/test_routing_cli.py tests/test_features_registry.py tests/test_features_doc.py` passes.
- [ ] `tests/test_routing_cli.py` covers: the fixture in a tmp git repo shows two different models for plan and implement (text and `--json`); a harness override shows `harness` as its layer; unknown stage, role and harness each exit 1 with `unknown_stage`/`unknown_role`/`unknown_harness`; a missing and an invalid policy exit 2; the command writes no file.
- [ ] The docs' JSON override examples are parsed from the Markdown by a test and validate.

## Files
- src/agentic_pipeline/routing_cli.py (new), cli.py, features.py; README.md (generated part)
- docs/model-routing.md, tests/test_routing_cli.py (new), tests/fixtures/

## Out of scope
Resolver behaviour in `model_routing.py`; adapters (another PR edits the adapter text in the same doc, so keep your doc edits in new sections).

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
