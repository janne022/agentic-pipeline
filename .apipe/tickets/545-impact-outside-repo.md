# Ticket 545-impact-outside-repo: apipe impact refuses targets outside the repo

issue: #545
branch: claude/545-impact-outside-repo

## Goal
`apipe impact` accepts a target such as `../x` as a seed if that file exists outside the repository, which tells the caller whether it exists. Refuse targets outside the repo.

## Requirements
1. In `impact._resolve_targets` (`src/agentic_pipeline/impact.py`, ~330) a target counts as a file only if it resolves inside `repo`, symlinks included. The same check comes before the file-existence check, so an outside target gets the same error whether or not the file exists.
2. An outside target falls through to the node-id and name lookups, then to the existing `GraphError` text. The message echoes only what the caller passed.
3. Valid targets keep working: repo-relative paths, absolute paths inside the repo (Windows separators and drive-letter case too, if they work today), node ids, symbol names, files listed in the snapshot but deleted from disk, and `./src/x.py` if it works today.
4. A seed is reported in the same form as today.
5. If other code on the same path reads files named by a caller (`impact.py` only), apply the same check there.

## Acceptance
- [ ] Tests: `../x` existing and missing give the same error; an absolute path outside; a symlink inside the repo that points outside (skipped where symlinks cannot be created); `src/../../x`; a repo path that is a prefix of another directory (`/a/repo` and `/a/repo2`).
- [ ] Tests for the valid forms of requirement 3.
- [ ] `pytest --noconftest tests/test_impact.py` and the CLI tests pass.

## Files
- src/agentic_pipeline/impact.py, tests/test_impact.py

## Out of scope
The store-unchanged test for the MCP graph tools (needs #543). The PR says "Part of #545".

## Decisions
- Run the decision-citation gate and cite whatever it names.
