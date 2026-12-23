# Ticket 624-role-guidance: Role guidance: enforcers and advisory commands (#624, #335)

issue: none
branch: none

## Goal
One batch of role text changes, so that the owner renders once: name the enforcer of a structural rule (#624), and make the advisory commands findable (#335 items 2, 8 and the `worktrees` / `report delegation` comment).

## Requirements
1. Read #624 and #335, and all of src/agentic_pipeline/agent_roles_data. Apply the diff in #624 to planner.md and spec-verifier.md, adapted if the text has moved.
2. Name each advisory command once, in the role where it helps, in one short line saying when to use it: `impact`, `probe`, `conventions`, `deps scan`, `advise`, `ux-report`, `spec lint`, `worktrees`, `report delegation`. Check with `--help` that each command exists and does what the line says. Leave out a command that is checkout-only or does not help a role, and say so in the PR.
3. Only name commands the role can run with its tools. Roles without a shell get none.
4. Keep always-loaded text short: at most 12 new lines per role. No role gains or loses a tool; manifest.json tool lists do not change.
5. Update the `known_gap` entries in features.py that this closes and the stale text near lines 135-140 there, and regenerate the README list the way its test expects.
6. The checked-in rendered role files are owner-only. Do not write them and do not work around the guard. The PR body has a section "Owner step" with the exact commands that render ALL roles including the optional designer: tests/test_agent_roles.py and tests/test_install_claude_design.py must both pass afterwards. Prove the commands by rendering into a temporary directory outside the repository and comparing.

## Acceptance
- [ ] The rendered text of every role (in a temporary directory) contains the new lines, and the tool lists equal main's.
- [ ] A test fails when a role file names an `apipe` command that does not exist.
- [ ] `wsl_pytest tests -k "features or roles" -m "not slow"`: every failure is only about the checked-in rendered files; list them.

## Files
- src/agentic_pipeline/agent_roles_data
- src/agentic_pipeline/features.py
- README.md
- tests

## Out of scope
- The checked-in rendered role files, AGENTS.md, install_claude.py.
- The reviewer's evidence (#747).

## Decisions
- Run the decision-citation gate and cite what it names.
