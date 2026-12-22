# Ticket 781-reviewer-isolation: The reviewer session loads nothing the worker can change

issue: none
branch: none

## Goal
The belt's reviewer session loads nothing that the reviewed worker can change (#781).

## Requirements
1. Every read-only role that the claude adapter starts gets: `--restricted`, `--setting-sources user`, `--disable-slash-commands`, `--strict-mcp-config`, `--settings <trusted>` and the environment variable `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`. The working directory stays the feature's worktree, so that Read, Grep and Glob work there. The comment on #781 has the live test of these flags.
2. `<trusted>` comes from the installed station, outside the worktree, and holds the pipeline's guard hook as `apipe install claude` renders it. It is written by the belt to its own state folder or passed inline; a worker cannot write it. Inherited variables that would turn project files on again (for example `CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD`) are removed from the reviewer's environment.
3. `_check_argv` refuses to start a read-only role whose command line or environment lacks any of these, with `unsafe_reviewer_permissions`.
4. A Claude Code that does not support `--restricted` is found before a run starts any worker, and the run stops with a typed reason that names the needed version (2.1.248), like the `gh` check of #744. No fallback to the old flags.
5. A resumed reviewer session gets the same flags.
6. Write roles keep their flags. Say in the PR what a worker session loads from the worktree, and whether a worker of an earlier milestone can influence a later one; fix nothing there.
7. `accept_base_roles`: a tree that names a role twice is refused (`agent_render.py:433`), and a committed role that differs while the working file equals the station's text gives a note (`agent_render.py:505`).

## Acceptance
- [ ] Tests on the built command line and environment, for start and resume, and one per missing part for `_check_argv`.
- [ ] A test with a fake `claude` that records its arguments and environment, in a worktree with a planted hook, default agent and second reviewer file: nothing from them is passed.
- [ ] Tests for a too old, missing and unreadable Claude version.
- [ ] `wsl_pytest tests -k "claude_adapter or belt or agent_render or station_upgrade or preflight" -m "not slow"` passes.
- [ ] docs/portable-lifecycle-contract.md and docs/trial-runbook.md say what the reviewer loads and which version is needed.

## Files
- src/agentic_pipeline/claude_adapter.py, belt_claude.py, agent_render.py, the start check in belt.py
- tests, docs

## Out of scope
- Giving the reviewer test or CI results (#747), other harnesses (report whether codex and opencode have the same gap).

## Decisions
Check `decisions_list` for the changed paths.
