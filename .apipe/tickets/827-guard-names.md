# Ticket 827-guard-names: The guard's check of agent spawns rests on checked names

issue: none
branch: none

## Goal
The guard's check of agent spawns rests on facts, not memory (#827, follow-ups of #819).

## Requirements
1. The list of Claude Code's built-in agent names (`role_names.py`, `CLAUDE_AGENTS`) is checked against a source: the official documentation and the strings of an installed `claude`. The document or a comment says where each name comes from and for which version. Names found in the installed program but not documented (`worker`, `workflow-subagent`) are judged and either added or left out with the reason.
2. Listing a built-in name under `roles:` in `.apipe/pipeline.yaml` gives no permission to spawn it.
3. The `Workflow` tool: find out whether it lets a main session start agents that are not listed. If so, the hook judges such a call like a spawn when it receives it. The hook's matcher in the settings file is the owner's step: do not edit it; put the exact line in the PR body.
4. The guard refuses role entries that `apipe ext validate` rejects (for example an empty mapping) and a manifest with a duplicate role key: no extra role is allowed then, with a message that names the entry. An unreadable manifest still allows no extra role.
5. `docs/extending.md` and `docs/install-claude.md` say what is judged.

## Acceptance
- [ ] For each built-in name a test: listed under `roles:`, its spawn is refused.
- [ ] Tests for an invalid role entry, a duplicate key, an unreadable manifest and a valid role beside an invalid one.
- [ ] A test with a real-shaped `Workflow` payload, or the PR explains with a source why the tool cannot start agents.
- [ ] The roles this repository ships and every role that is allowed on main today are still allowed.

## Files
- `src/agentic_pipeline/guard_hook.py`, `src/agentic_pipeline/role_names.py`, their tests, `docs/extending.md`, `docs/install-claude.md`

## Out of scope
- Any settings file, AGENTS.md (other work changes it), and other guard rules.

## Decisions
- `user-extensions`: the guard is spine and is never weakened; roles of a repository may be added.
