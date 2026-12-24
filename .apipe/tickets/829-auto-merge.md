# Ticket 829-auto-merge: apipe run merges an approved feature when the setting allows it

issue: none
branch: none

## Goal
A setting lets `apipe run` merge an approved feature itself (#829, owner decision of 23 December 2026). Off by default, on in this repository.

## Requirements
1. New boolean `release.auto_merge` in `.apipe/pipeline.yaml`, default false. It needs `release.enabled: true`; true without it, or another type, is a config error. `release.enabled` alone keeps its present meaning, so no existing setup starts merging after an upgrade. The vendored manifest reader knows the key.
2. The setting is read where `release.enabled` is read: the controller's own root, never the candidate worktree. A feature cannot switch it on for itself.
3. With the setting on and a `mergeable` decision, the belt calls `submit_release` with the reviewed head pinned and a key that stays the same for that head, then `verify_landing`, and ends with "merged" and the landed commit. The belt never calls `gh pr merge` itself and adds no way around a check in `submit_release` or `merge_exec`.
4. Any other decision (not yet, blocked) ends as today. A refusal by the controller stops the run with its reason and next step, and merges nothing.
5. Changes to workflows, the `gates:` block or extensions still need the owner (D-M2): the run stops and says so. The `release:` block is added to that list.
6. Unknown outcome: never merged again. A restarted run that finds the feature in `MERGING` reads the PR: merged, then `verify_landing`; proven unmerged or unknown, then a stop with the documented command. A kill at any point between the request and the landing is covered.
7. `apipe run --no-merge` ends one run with the merge decision although the setting is on. There is no flag that turns merging on.
8. The run's output, JSON, exit codes, board and widget know "merged". The start of the run prints whether it will merge.
9. This repository's `.apipe/pipeline.yaml` gets `release: {enabled: true, auto_merge: true}`. The `gates:` block does not change.
10. docs/decisions/user-extensions.md and .apipe/decisions.json: "the belt never merges" is amended with the date and the owner's words: GitHub stays the merge authority, and the belt merges only through the controller's release step when the owner's setting allows it.
11. `release.owner_paths` (owner decision of 23 December 2026) lists files and folders that such a run leaves to the owner: without the key the agent instructions (`CLAUDE.md`, `AGENTS.md`, `CLAUDE.local.md`, `.claude/skills/`, `.claude/commands/`, `skills/`), `[]` turns it off, the fixed D-M2 list stays fixed. Case is ignored. It is read from the controller's own root, never the pull request, and the entries of the start of the run and of the merge both count. A merge by hand is unchanged.

## Acceptance
- [ ] First failing, with the real `Controller` and `merge_exec` over a fake `gh`: setting on, approved feature, merged once and landing verified; setting off, no merge command.
- [ ] No merge command is run for: a moved head, red or pending CI, a missing or later negative review, a conflict, a draft or closed PR, a changed base, D-M2 paths, a `release:` change in the PR, the setting only in the candidate worktree, `--no-merge`.
- [ ] Kills before the request, between request and merge, between merge and record, and before `verify_landing`; a timeout of the merge command; each followed by a restart: at most one merge command that can take effect, and a correct end.
- [ ] A feature that ended with a merge decision before the change is merged by the next `apipe run` with the setting on.
- [ ] The whole `unit` selection passes; `scripts/doc-stale.py docs` exits 0; every text that says that the run never merges is corrected.

## Files
- src/agentic_pipeline/manifest.py and its vendored copy, belt.py (`_merge_decision`, about 1911), belt_claude.py (`ClaudeMerge`), cli.py, _controller_release.py (`_release_enabled`, `submit_release`), mergedecide.py (`enforcement_diff_paths`), local_board.py, .apipe/pipeline.yaml, docs, README.md, tests

## Out of scope
- The merge method (rebase), a merge queue, GitHub's own auto-merge, deleting branches, releases and tags.

## Decisions
Amends `user-extensions` (owner decision in #829). `deterministic-ci-waits` still holds: GitHub remains the merge authority. Check `decisions_list` for the changed paths.
