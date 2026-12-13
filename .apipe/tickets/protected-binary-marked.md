# Ticket protected-binary-marked: Weakened-test check reads files that git marks as binary

issue: none
branch: claude/protected-binary-marked

## Goal
The check for weakened tests sees a protected file that git shows as binary. `protected_set.diff_findings` runs its own `git diff -U0`, so a test file that is marked `binary` or `-diff`, or that holds a NUL, can lose its assertions without a finding. #565 fixed the same gap for the diff gates with `gitdiff.read_range_diff`.

## Requirements
1. `protected_set.diff_findings` gets its text through the shared reader of `gitdiff.py`. Extend that reader by the few options it needs (no renames, two revisions) instead of copying it. The results for the diff gates stay byte-identical.
2. A protected file that stays binary after the reader's rules (real binary, accepted gap) and was modified gives a finding of its own, because its change cannot be judged. Choose the mode name after the existing ones, and check every consumer of the modes. A protected file that was binary before and after, such as a screenshot baseline or a fixture image under `tests/`, must not become a new refusal for ordinary work: state the rule you choose and why. Added and deleted files behave as today.
3. `detect_weakening` and the parsing stay as they are for diffs without such files.
4. `test_correction.correction_diff_hash` hashes the bytes of `git diff`. Find out whether two different contents of a binary-marked test file can give the same hash (the `index` line holds abbreviated blob ids; `--no-textconv` is missing, so a textconv driver or `core.abbrev` may matter). If they can, fix it so that the hash covers the full content (for example `--full-index`, `--binary` or `--text`, `--no-textconv`). If the fix changes the hash of plain diffs, say what happens to requests that are open when the code is updated, and prefer a solution that keeps them valid or refuses them clearly.
5. A failing git command is refused as today, never read as "no finding".
6. Follow-ups from the second review of #565, in `gitdiff.py` and its tests:
   a. A small file with a NUL, no extension and no `#!` is skipped when more than 1 in 8 of its bytes is a NUL. Look for a rule that reads such a file and still skips UTF-16 files and real binaries; if there is none, document it.
   b. `test_glob_colon_paren_and_newline_paths_are_literal` passes without `--literal-pathspecs`: add a neighbour that a glob would match and that must stay unread.
   c. Add tests that fail without the symlink check in `_worktree_head` and without the rule on known binary extensions.

## Acceptance
- [ ] Failing first: a test file that loses an assertion gives the same finding when it is marked `binary`, `-diff` or `diff=<driver>` with textconv, or holds a NUL in a comment.
- [ ] Tests for requirement 2: a changed image baseline, a test file replaced by binary data, an added and a deleted binary file.
- [ ] Tests for requirement 4 with a textconv driver, `core.abbrev=4` and a binary-marked file.
- [ ] Each test of requirement 6 fails when the named rule is removed (checked once, reported).
- [ ] The outputs of `diff_findings` for the last 30 merge commits on `main` are the same before and after, or each difference is explained (one-time, in the PR).
- [ ] The tests of the changed modules and of their callers (controller verification, test corrections, protected set) pass in WSL, and the new tests natively on Windows.

## Files
- src/agentic_pipeline/protected_set.py, test_correction.py, gitdiff.py, vendored copies, tests

## Out of scope
New weakening rules, decoding UTF-16, changes to the diff gates' rules, the manifest's `gates:`.

## Decisions
- Run the decision-citation gate and cite whatever it names.
