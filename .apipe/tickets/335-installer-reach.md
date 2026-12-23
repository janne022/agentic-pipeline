# Ticket 335-installer-reach: A fresh target gets the skills its roles need (#335, #326)

issue: none
branch: none

## Goal
Issues #335 (items 3, 7, 13) and #326 (item #322): a fresh target repository gets the first-party skills its roles and `apipe run` need, and the doctor notices when they are missing.

## Requirements
1. Read the two issues and src/agentic_pipeline/install_claude.py (`design_files` near line 466, the raw compare near 463, the doctor near 994 and 1173). Check each item against origin/main first; skip what is done.
2. A plain `apipe install claude` copies an explicit, reviewed list of first-party skills: at least the `testing-*` skills `apipe run` requires (it stops with `testing_skills_missing` without them), every skill a rendered role refers to, and `pipeline-init`. Derive the required ones from the code or role data where possible; a test fails when a role or the run refers to a skill the install does not deliver. Kanban-only skills stay out.
3. An existing user file with other content is handled like the other installed files today: never overwritten silently.
4. The skills are in the wheel, so that a release install works. Test it.
5. Doctor: a missing or drifted skill that a role or `apipe run` needs is reported, with the command that fixes it.
6. The `impeccable-*.md` agent files are compared with line endings normalised; add a CRLF test.
7. `skills/pipeline-init` tells the agent to run `apipe docs agents` when several services are detected (check the exact command). Sync the generated copies with `python scripts/sync_claude_skills.py`; never edit the copies.
8. Remove the `known_gap` entries this closes in features.py, and regenerate the README list the way its test expects.
9. Tests first.

## Acceptance
- [ ] Test: after an install into an empty git repository, every skill named by a role and by the run's strategy exists there.
- [ ] Test: a second install changes nothing, and a user-edited skill is not overwritten silently.
- [ ] Test: the doctor reports a removed skill and is clean after a reinstall.
- [ ] Test: a CRLF checkout of the impeccable agents gives no doctor finding.
- [ ] `wsl_pytest tests -k "install or features or init or wheel" -m "not slow"` passes (state counts), and tests/test_architecture.py passes.

## Files
- src/agentic_pipeline/install_claude.py
- src/agentic_pipeline/features.py
- pyproject.toml, only if packaging needs it
- skills/pipeline-init
- README.md, docs/install-claude.md
- tests

## Out of scope
- New hooks in target repositories (delegation ledger, prompt guard).
- agent_roles_data and this repository's rendered role files.
- Changes to installed settings or the guard.

## Decisions
- `user-extensions`
- Run the decision-citation gate and cite anything else it names.
