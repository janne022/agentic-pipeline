# Ticket 531-opencode-bash: OpenCode read-only bash: compound commands and file mode

issue: #531
branch: claude/531-opencode-bash

## Goal
Find out whether OpenCode matches its bash permission patterns per command or against the whole command line, document it, and close the hole if it is the latter. Also give a newly created `opencode.json` the normal file mode.

## Requirements
1. Read OpenCode's source at a pinned version: the version this repo already documents or supports (see `docs/opencode-integration.md` and the capabilities table), else the latest release tag. Use `gh api` or `curl`; do not install anything. Find where the bash tool asks for permission and how it derives the strings it matches. Cover `;`, `&&`, `||`, `|`, newline, `$(...)`, backticks, process substitution and `>` redirection. If the source cannot be read, report `blocked`; do not write from memory.
2. `docs/opencode-integration.md` states the result for each of those, with permalinks to the pinned tag or commit, and the OpenCode version.
3. If a compound form is not split before matching, `READ_ONLY_BASH` (`src/agentic_pipeline/agent_render.py`) denies command lines containing it. The last matching pattern wins, so these denies come last. Test it with a small matcher in the test that follows OpenCode's documented rules (wildcard semantics and last match wins, cited): the compound commands are denied, and every command the table allows today stays allowed. A denied `|` or `>` inside a quoted argument is acceptable; say so in the comment.
4. If they are split, do not add patterns. Add a test that pins the table's order (blanket deny first), if none exists, and correct the comment above the table if it is wrong.
5. `_atomic_write` in `agent_render.py`: a new file gets the mode a plain `open()` would give (0666 minus umask). An existing file keeps its mode, as today. Do not change the process umask in a way other threads can see; say in the PR how you read it.

## Acceptance
- [ ] The doc section exists with the version and permalinks.
- [ ] The tests of requirement 3 or 4.
- [ ] Linux test: with umask 022 a new `opencode.json` is 0644, with 077 it is 0600; an existing 0600 file stays 0600.
- [ ] The existing agent-render, OpenCode init/doctor and router tests pass (name them in the PR).

## Files
- src/agentic_pipeline/agent_render.py, docs/opencode-integration.md, the matching test file

## Out of scope
Codex rendering; new allowed commands; a sandbox.

## Decisions
- Run the decision-citation gate and cite whatever it names.
