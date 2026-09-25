## Requirements

- [x] Add the `gatekeeper` skill manual for the review authority.
- [x] Cover acceptance-contract review, exact-head C1 CI, R1-R3 recovery, G-E2/G-E3, R-O4, UI evidence, and review/merge mechanics.
- [x] Reference, rather than restate, incoming-pr-review, requesting-code-review, and pipeline-worker.
- [x] Install the skill in the qa-judge profile only.

## Acceptance

- [x] `skills/gatekeeper/SKILL.md` has valid frontmatter and the required G-E2, G-E3, R1, R2, R3, and R-O4 rules.
- [x] The C1 canonical check names are present verbatim.
- [x] The qa-judge profile lists the skill as enabled.
- [x] Repository tests pass locally: `uv run pytest -q` → exit 0 (157 passed).
- [x] Diff whitespace check: `git diff --check` → exit 0.
- [ ] CI is green on the exact PR head and the delegated planner review is posted as a PR comment before rebase-merge.
