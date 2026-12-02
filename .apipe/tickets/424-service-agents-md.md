# Ticket 424-service-agents-md: docs agents: per-service AGENTS.md, no per-service CLAUDE.md

issue: #424
branch: claude/424-service-agents-md

## Goal
Issue #424 requirement 2 (service half): `apipe docs agents --write` writes one `AGENTS.md` per service and no per-service `CLAUDE.md`. Claude Code loads a subdirectory AGENTS.md natively when that folder has no CLAUDE.md, so a per-service CLAUDE.md is unnecessary. Root `CLAUDE.md` handling agrees with `apipe install claude`, which (in a parallel PR) makes root CLAUDE.md exactly `@AGENTS.md\n`.

## Requirements
1. `src/agentic_pipeline/agentdocs.py` `_build`: for a service directory (rel != "."), plan only `<rel>/AGENTS.md`; never create, modify or require `<rel>/CLAUDE.md`. If a service CLAUDE.md already exists, `check` reports `<rel>/CLAUDE.md: hides AGENTS.md; delete it or import @AGENTS.md` only when it neither contains an `@AGENTS.md` line outside fences (`_has_import_outside_fences`) nor the import markers; `write` never deletes files.
2. Repo root (rel == "."): if root CLAUDE.md is missing, write exactly `@AGENTS.md\n` (no IMPORT_BEGIN/END markers). If it exists and already has `@AGENTS.md` outside fences, or carries the import markers block, leave it unchanged (existing behaviour). Otherwise keep the existing behaviour of appending the import block.
3. `agentdocs.py` must stay stdlib-only and self-contained: `apipe init` vendors it byte-identical to `.apipe/pipeline/agentdocs.py`. If a vendored copy is committed in this repo under `.apipe/pipeline/agentdocs.py`, update it to stay byte-identical (Grep for a test that compares them).
4. Update help/description strings: `cli.py` line ~160 `generate AGENTS.md (+ CLAUDE.md import) per service` -> `generate AGENTS.md per service`; `features.py` line 70 description likewise (only that line; another PR edits other lines of features.py). Update docs that describe `apipe docs agents` (Grep `docs agents`).
5. Do NOT edit `install_claude.py`, root CLAUDE.md/AGENTS.md of this repo, guard files, the activity ledger, `.claude/**`.

## Acceptance
- [ ] Test (tests/test_agentdocs.py): a fixture repo with two services (`svc-a/pyproject.toml`, `svc-b/package.json`) after `write` has `svc-a/AGENTS.md`, `svc-b/AGENTS.md`, no `svc-a/CLAUDE.md`, no `svc-b/CLAUDE.md`, root CLAUDE.md bytes == `b"@AGENTS.md\n"`, and `check` returns no problems.
- [ ] Test: root CLAUDE.md already equal to `@AGENTS.md\n` stays unchanged; a root CLAUDE.md with user text and no import gets the import block appended (unchanged behaviour).
- [ ] Test: a pre-existing `svc-a/CLAUDE.md` with plain text makes `check` report the hides-AGENTS.md problem; with an `@AGENTS.md` line it reports nothing; `write` does not delete it.
- [ ] Existing tests in tests/test_agentdocs.py and tests/test_agentdocs_refactor.py updated where they expected per-service CLAUDE.md, and pass under `wsl_pytest`.
- [ ] Gates pass: secrets, g0-laziness, db-guard.

## Files
- src/agentic_pipeline/agentdocs.py (+ vendored copy if one is committed)
- src/agentic_pipeline/cli.py (help string), src/agentic_pipeline/features.py (line 70 only)
- tests/test_agentdocs.py, tests/test_agentdocs_refactor.py
- docs describing `apipe docs agents`

## Out of scope
- Wiring per-service docs into `apipe init` (#417 is open).
- `apipe install claude` and root AGENTS.md rules block (separate PR).
- Generating AGENTS.md for this repository.

## Decisions
- `user-extensions` (scope src/agentic_pipeline/**): no spine element changes.
- `deterministic-ci-waits` (scope src/agentic_pipeline/**): untouched; cited for scope.
