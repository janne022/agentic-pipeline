# Ticket 773-install-errors: The Claude install stops before its first write and keeps line endings

issue: none
branch: none

## Goal
`apipe install claude` stops before its first write, with a message that names the path, when the target cannot be written; and it keeps the user's line endings (left over from #773, #766 and #475).

## Requirements
1. All targets are checked before the first write. Exit 2, nothing written, the right path named, for:
   - `.claude` as a plain file or a dangling link;
   - `.apipe`, `.apipe/pipeline`, `.github` or `.github/workflows` that exists but cannot be read, or cannot be written where the installer writes;
   - a design file that is read-only, or whose folder cannot be written, also with `--force`.
   One preflight function covers them; no separate rule per case.
2. An `OSError` that still happens during the writes ends in a message with the path and what was already written, not in a traceback.
3. `--force` on an AGENTS.md with Windows line endings replaces only the managed block and keeps the file's line endings and every byte around the block. A file with mixed endings keeps them outside the block.
4. When the impeccable script is only missing, the doctor says to run the installation again, not to replace a path.
5. The doctor compares the generated workflow with what `apipe ci-template` makes for the manifest, and reports a difference as a finding, if the target has a committed manifest. If that cannot be told apart from a deliberate change, it is a warning that does not fail; say which you chose and why.
6. The shipped rules block says in one sentence that the enforcement applies where the guard hook is active and the gates run in CI. Every other sentence stays as it is; `tests/test_rule_enforcers.py` and AGENTS.md in this repository follow the block.

## Acceptance
- [ ] A test for each case of requirement 1 that compares the whole tree before and after. Permission cases are skipped for root and on Windows with a reason, and run in CI.
- [ ] A test with a write that fails halfway.
- [ ] Byte comparison tests for LF, CRLF and mixed files.
- [ ] A fresh install and an upgrade of an unchanged older install still pass the doctor, on Windows and Linux.

## Files
- `src/agentic_pipeline/install_claude.py` (`_unusable_dir`, the settings write, the design loop, the managed block), `tests/test_install_claude*.py`, `tests/test_install_whole_path.py`, `docs/install-claude.md`

## Out of scope
- Which skills are shipped, removing files the installer wrote (#766), roles and settings content.

## Decisions
- `user-extensions`: the installer never changes what the user added.
