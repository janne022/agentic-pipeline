# Ticket 597-release-v030: Release v0.3.0 with patch notes

issue: #597
branch: claude/597-release-v030

## Goal
Release v0.3.0: patch notes for everything merged since v0.2.0 and the version bump in one PR (#597).

## Requirements
1. `docs/releases/v0.3.0.md` (create `docs/releases/` if missing), written for a user of agentic-pipeline, not as a list of PR titles. Source: `git log --merges v0.2.0..origin/main` (about 107 merges) and the closed issues of milestone v0.3.0 (`gh issue list --state closed --milestone v0.3.0`). Read the PR bodies (`gh pr view <n> --json title,body`) for what changed; do not invent.
   - Start with a 3-5 line summary of the release's headline: architecture rules as code (ruff/mypy ratchet, repository contracts, decisions name their enforcer, the target-repository `architecture` gate with `apipe architecture export`), Windows UTF-8 handling, gate pinning and release smoke, guard hardening.
   - Group by area: guard; gates (incl. architecture gate); lint/types and architecture contracts; graph and MCP; controller and belt; decisions; install, release and docs; fixes. Each item one or two sentences on what changed for the user, ending with the PR (and issue) number as `(#NNN)`.
   - "Upgrading": commands to run (e.g. `uv sync`, re-render agents if role data changed, `apipe ci-template` if the CI template changed — check), behaviour that changed, and everything that now refuses what it allowed before (guard refusals, gates that now fail closed, the decisions compiler requiring `enforced_by`, the architecture gate failing in the vendored runner when `architecture:` is declared).
   - "Known gaps": the open issues that matter (#590 / #591 / #582 guard push parsing, #613 guard_plugin UTF-8, #634 item 3, #609, #475, #624, #419-#421/#545 graph MCP, #619 item 2), one line each.
2. Version bump: `python scripts/release.py bump minor` on this branch (updates pyproject.toml and uv.lock to 0.3.0). Do not tag; do not run `release.py tag`.
3. If `docs/release.md` describes where patch notes live, keep it accurate (add one line about `docs/releases/vX.Y.Z.md` if absent).
4. No other changes.

## Acceptance
- [ ] `docs/releases/v0.3.0.md` exists with summary, area groups, Upgrading and Known gaps; every PR number cited is a merged PR in `v0.2.0..origin/main` (a test or a one-off check command in the PR body: list the cited numbers and show each is in the merge log).
- [ ] `pyproject.toml` version is 0.3.0 and uv.lock is updated by the bump script; `uv lock --check` (or the repo's lock test) passes.
- [ ] tests/test_release*.py (whatever covers scripts/release.py), tests/test_docclaims.py, tests/test_doc_stale.py pass in WSL.

## Files
- docs/releases/v0.3.0.md, pyproject.toml, uv.lock, docs/release.md (one line at most)

## Out of scope
Tagging and publishing (the orchestrator does it after merge), code changes.

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
