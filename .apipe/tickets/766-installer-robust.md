# Ticket 766-installer-robust: The installer survives odd targets and keeps edits

issue: none
branch: none

## Goal
`apipe install claude`, its doctor and `apipe init` do not crash on an odd target, and do not lose edits (#766 "From the review of #791" and "Follow-ups from the rework of #761", #773 first open item).

## Requirements
1. `.claude` as a plain file or a dangling link: the install stops before its first write, with a message that names the path. Nothing is written, `station.json` included. The same for any other directory the installer needs that is a file or a link that leads nowhere.
2. Design files (`install claude --design`, and the doctor on such a target): a symlink that WSL created or an unreadable file at a design path, or at a parent directory, does not crash on Windows with Python 3.11 or 3.12. Use the same check as the skills (`_obstacle`), keep the file and name it. (`_design_file_state`, `_design_findings`)
3. `apipe install claude` writes `.apipe/pipeline.yaml.proposed` by the same rule as `apipe init` since #791: with the hash line, an edited file is kept and named, `--force` replaces it. One implementation for both.
4. `apipe init`: the PR template that v0.1.0 published is a known version, so an untouched copy is updated; the comment that nothing was published before the rename is corrected.
5. `apipe init`: a kept proposal from before #791 gets a message that says how to renew that one file (delete it, run `apipe init`). `--gate-source release` with a kept proposal says that the sha256 was not recorded in it.

## Acceptance
- [ ] Failing tests first for each requirement; the Windows-only cases run on Windows with Python 3.12 and are skipped on Linux with the reason.
- [ ] Requirement 1 compares the whole target tree before and after.
- [ ] Init then install, and install then init, on one target: edited proposals stay, untouched ones are renewed.
- [ ] `wsl_pytest tests -k "install or doctor or init or skill or wheel" -m "not slow"` passes, and on Windows `uv run pytest tests/test_install_claude.py tests/test_install_claude_skill_paths.py tests/test_install_whole_path.py tests/test_init_keeps_edits.py -q`.
- [ ] docs/install-claude.md says what is kept and what stops the install.

## Files
- src/agentic_pipeline/install_claude.py, init.py, tests, docs/install-claude.md

## Out of scope
- Removing files that are no longer shipped, an uninstall, the skill texts, the doctor and a changed workflow.

## Decisions
Check `decisions_list` for the changed paths.
