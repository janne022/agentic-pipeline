# Ticket 809-guard-spawn: The installed guard sees agent spawns and a handoff names refused commands

issue: none
branch: none

## Goal
The guard that `apipe install claude` installs sees agent spawns, a handoff names the refused commands, and the documents name both required checks (#809).

## Requirements
1. `HOOK_MATCHER` in install_claude.py also names the tools in `SPAWN_TOOLS` of guard_hook.py (`Agent`, `Task`). One test ties the two lists together, so that a later change to one fails without the other.
2. The doctor reports an installed hook with the old matcher as outdated and names `apipe install claude --force`. The forced install replaces our old entry and leaves the user's own hooks alone.
3. Before the matcher changes, list what the spawn rule will newly refuse in a target repository (main session, subagent, a role outside the list, a call without a role, an agent the user defined). If a normal use that the documents promise would be refused, stop and report instead of loosening the rule.
4. handoff.py reads the key that activity_ledger.py writes (`shape`). Entries written with the old key do not exist; do not add a fallback without evidence.
5. AGENTS.md and docs/rule-enforcers.md say that `unit` and `pr-checklist` are required on `main`.

## Acceptance
- [ ] First failing: a test installs into a temporary repository, reads the hook from the written settings, and feeds it a main-session spawn of a role outside the list; the matcher matches and the hook exits 2. An allowed role passes.
- [ ] The doctor reports the old matcher; after `--force` it is clean, and an unrelated user hook is unchanged.
- [ ] tests/test_handoff.py builds its entries with the ledger's own writer and shows the refused command.
- [ ] docs/install-claude.md (table row and the text on the spawn rule) and the docstring of guard_hook.py match the code; `scripts/doc-stale.py docs` exits 0.
- [ ] The whole `unit` selection passes.

## Files
- src/agentic_pipeline/install_claude.py, handoff.py, guard_hook.py (docstring only), tests, docs/install-claude.md, docs/rule-enforcers.md, AGENTS.md (outside the generated rules block)

## Out of scope
- This repository's own `.claude/settings.json`: only the owner changes it. Say in the report whether it needs the new matcher.
- The generated rules block (`RULES_BODY`), other guard rules.

## Decisions
Check `decisions_list` for the changed paths.
