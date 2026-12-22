# Ticket 595-release-v040: Release v0.4.0: patch notes and version bump

issue: #595
branch: claude/595-release-v040

## Goal
Prepare release v0.4.0 (#595 requirements 1 and 2): patch notes and the version bump in one PR. Tagging and publishing (requirement 3) happen after merge and are the owner's step.

## Requirements
1. Read docs/release.md and scripts/release.py for the process. Find the previous tag (`git tag --sort=-v:refname | head`), and the merged PRs since it (`git log --merges <tag>..origin/main`), plus the closed issues of milestone v0.4.0 (`gh issue list --milestone v0.4.0 --state closed`).
2. Write `docs/releases/v0.4.0.md` in the style of `docs/releases/v0.3.0.md`: for a user of agentic-pipeline, grouped by area (guard, gates, graph and MCP, controller and belt, install and docs, fixes), each item 1-2 sentences on what changed for the user, with the PR/issue number. An "Upgrading" section (commands to run, e.g. `uv sync` and `apipe install claude --force`; behaviour that now refuses what it allowed, e.g. guard push refusals, approve-contract computing the hash, `layer_without_cases`). A "Known gaps" section naming the open follow-ups that matter (e.g. #543 pending, #680 watch, #699, #483).
3. Run `python scripts/release.py bump minor` (check its exact CLI first) on the branch so the version moves to 0.4.0; include whatever files it changes.
4. Do not tag or push a tag.

## Acceptance
- [ ] `docs/releases/v0.4.0.md` exists, follows the v0.3.0 structure, and every item cites a merged PR or closed issue.
- [ ] The version files show 0.4.0 (`release.py` output shown).
- [ ] Any release/version test passes (find it: tests -k "release or version"), via wsl_pytest.

## Files
- docs/releases/v0.4.0.md
- files changed by `release.py bump minor`

## Out of scope
Tagging, publishing, closing the milestone.

## Decisions
- Run the decision-citation gate and cite what it names.
