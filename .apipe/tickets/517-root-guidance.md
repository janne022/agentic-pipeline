# Ticket 517-root-guidance: Shorten root AGENTS.md and cap its size

issue: #517
branch: claude/517-root-guidance

## Goal
Issue #517, first part: make this repository's root `AGENTS.md` (about 13 KB, loaded by every session and subagent) shorter by moving reference detail to `docs/` and dropping text it states twice, and stop it growing again with a byte-budget test. Every rule survives.

## Requirements
1. Edit only the hand-written part of root `AGENTS.md`. The managed block between the `apipe:claude-rules` markers stays byte-identical to `install_claude.rules_block()`.
2. Remove duplication inside the file: "How work moves" restates most of the managed block ("Pipeline rules"). Keep only what the block does not say (label command, tickets, `Parallel reviews`, the CI runner facts, triage drafts, the threat-model rule for guard rewrites, posting the verdict, `qa-judge` not being sandboxed), and refer to the block for the rest.
3. Move reference detail to docs with a one-line pointer each: the vendored-code rules, and the guard's internals (launch mode, push-gate base resolution, exit-code mapping). Use an existing page when one covers the topic (check docs/install-claude.md first); do not duplicate text already there.
4. Keep in the root file, in short form: every guard rule an agent can run into (including the poll rule `G-P` and the search nudge, which the file does not mention yet), the message-file locations, the `PIPELINE_GUARD_DISABLE` note, and that agents cannot edit the guard's configuration.
5. Keep the "Efficient tool use" section unchanged; a later PR owns it together with the role files.
6. Add a test with a byte budget for root `AGENTS.md` (LF-normalised). Target 9,500 bytes or less; set the budget at most 500 bytes above the final size. The failure message says to move detail to docs/ rather than raise the budget.
7. The file stays stable text: no dates, counts or run ids that change over time.

## Acceptance
- [ ] The budget test passes, and fails when the file is padded past the budget (tested through a helper on synthetic text).
- [ ] The managed block in `AGENTS.md` equals `rules_block()` (test).
- [ ] Every path and command the root file points to exists (existing doc-claim tests, plus a check that each linked docs page exists).
- [ ] A table in `.apipe/scratch/517-moves.md` (not committed) maps every removed sentence or rule to where it now lives; the PR body carries it.
- [ ] `wsl_pytest` passes on the new test file, tests/test_install_claude.py, tests/test_tickets.py, tests/test_citemplate.py, tests/test_docclaims.py, tests/test_features_doc.py, tests/test_claude_code_setup.py and every other test that reads AGENTS.md or an edited docs page (Grep).

## Files
- AGENTS.md
- docs/install-claude.md, and one other docs page if the vendored-code rules have no home
- tests/test_agents_md_budget.py (new)

## Out of scope
- `RULES_BODY` in install_claude.py, `src/agentic_pipeline/agent_roles_data/**`, `.claude/**`, guard code.
- Changing, weakening or adding rules.

## Decisions
- none
