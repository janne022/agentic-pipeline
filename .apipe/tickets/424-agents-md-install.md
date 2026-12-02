# Ticket 424-agents-md-install: install claude: rules block in AGENTS.md, CLAUDE.md is @AGENTS.md

issue: #424
branch: claude/424-agents-md-install

## Goal
Issue #424 requirement 1: `apipe install claude` writes its managed rules block into `AGENTS.md`, and root `CLAUDE.md` becomes exactly the one line `@AGENTS.md`, so every Claude Code version and Codex/OpenCode read the same text. This repository's own `CLAUDE.md` is migrated the same way.

## Requirements
1. In `src/agentic_pipeline/install_claude.py` (`install`, `apply_block`, `doctor`): the rules block (same `BLOCK_BEGIN`/`BLOCK_END` markers, same `rules_block()`) is managed in `<target>/AGENTS.md` via `apply_managed_block`. Text outside the markers in AGENTS.md is never touched.
2. Root `CLAUDE.md` target content is exactly `@AGENTS.md\n` (constant, e.g. `CLAUDE_MD = "@AGENTS.md\n"`). Cases:
   - missing -> written.
   - equal after normalising CRLF and trailing whitespace -> unchanged.
   - contains only the old rules block plus whitespace -> migrated without `--force`: block removed, file becomes `@AGENTS.md\n`.
   - anything else (user content, with or without the old block) -> a conflict `CLAUDE.md: holds content; --force moves it into AGENTS.md` without `--force`; with `--force` the old rules block is dropped, the remaining content is appended to AGENTS.md (after AGENTS.md's existing non-block text, before the managed block; nothing lost, a line `@AGENTS.md` in the residual is dropped), and CLAUDE.md becomes `@AGENTS.md\n`.
   - `--dry-run` writes nothing and prints what it would write.
   Running install twice is idempotent (second run prints unchanged for both files).
3. `apipe install doctor --harness claude` (this is the "--check" the issue means; no new flag) reports: `AGENTS.md rules block missing`, `AGENTS.md rules block differs from this version`, and `CLAUDE.md is not exactly @AGENTS.md`. A clean install has none of these findings.
4. Migrate this repository: create root `AGENTS.md` with the full current `CLAUDE.md` content (the managed block regenerated to match `rules_block()` of this version), and set `CLAUDE.md` to exactly `@AGENTS.md`. Update wording inside it that says "CLAUDE.md" where it means this file (e.g. "the rules block in CLAUDE.md"). Update tests that read `REPO_ROOT / "CLAUDE.md"` for content (tests/test_tickets.py:424, tests/test_citemplate.py:391) to read AGENTS.md. Update `features.py` `discoverable_in` strings that say CLAUDE.md (lines ~56, 57, 122-126) to AGENTS.md; leave line 70 (`cli:docs agents`) alone, another PR owns it.
5. Update the module docstring and `docs/install-claude.md` (and any other docs that describe the CLAUDE.md block; Grep `rules block`) to describe AGENTS.md + the one-line CLAUDE.md.
6. Do NOT edit `.claude/**`, `.mcp.json`, `src/agentic_pipeline/agentdocs.py`, guard files or the activity ledger (other PRs own them).

## Acceptance
- [ ] Test (tests/test_install_claude.py): install into an empty tmp repo -> `CLAUDE.md` bytes == `b"@AGENTS.md\n"`, AGENTS.md contains `rules_block()`, and `doctor` returns 0 with no AGENTS/CLAUDE findings.
- [ ] Test: a target whose CLAUDE.md holds only the old block migrates without --force; a second install prints unchanged.
- [ ] Test: a target whose CLAUDE.md holds user text exits 1 with the conflict without --force and writes nothing; with --force the user text appears in AGENTS.md and CLAUDE.md is `@AGENTS.md\n`.
- [ ] Test: doctor reports `CLAUDE.md is not exactly @AGENTS.md` when CLAUDE.md has extra text.
- [ ] This repo: `CLAUDE.md` is exactly `@AGENTS.md`, AGENTS.md holds the former content and a block equal to `rules_block()`.
- [ ] `wsl_pytest` on tests/test_install_claude.py tests/test_tickets.py tests/test_citemplate.py and any features/docclaims test that reads features.py passes.
- [ ] Gates pass: secrets, g0-laziness, db-guard.

## Files
- src/agentic_pipeline/install_claude.py
- src/agentic_pipeline/features.py (discoverable_in strings only)
- CLAUDE.md, AGENTS.md (new)
- tests/test_install_claude.py, tests/test_tickets.py, tests/test_citemplate.py
- docs/install-claude.md and other docs mentioning the rules block

## Out of scope
- Per-service AGENTS.md / agentdocs (separate PR).
- Rewording or shortening the guidance itself (only CLAUDE.md -> AGENTS.md references change).
- Agent role files and `.claude/**`.

## Decisions
- `user-extensions` (scope src/agentic_pipeline/**): install still writes the same spine pieces; only the file holding the rules block changes.
- `deterministic-ci-waits` (scope src/agentic_pipeline/**): untouched; cited for scope.
