# Ticket 680-tree-audit: The tree audit and the rule table check see what they promise

issue: none
branch: none

## Goal
Two test helpers miss cases that their documents promise: the audit for writes into the source tree (#680, from the review of #810) and the check of the rule table (#475, from the review of #836).

## Requirements
1. **Tree audit** (`tests/tree_audit.py`, `tests/conftest.py`):
   - a write in the teardown of a module or session fixture after the last test is reported, by one more drain at the end of the session; the message says that an earlier test may have written it;
   - a write through a symlink into the tree is seen;
   - on Windows, `shutil.copy2` on Python 3.14, paths in another case and extended-length paths are seen;
   - the docstring names the blind spots that stay: subprocesses, sqlite and other C-level writes, `dir_fd` operations.
2. **Rule table** (`tests/test_rule_enforcers.py`): a sentence under a subheading of "Rules" also needs a row, and a quote may be listed only once over all tables, "Not a rule" included.
3. **docs/rule-enforcers.md:** the row for the PR body says that its gates run once the manifest is committed and block a merge only where they are required checks. In this repository `unit`, `pr-checklist` and `decision-citation` are required since 23 December 2026: correct every text that lists them (also the README's gate figure).

## Acceptance
- [ ] A failing test first for each item, with a planted write or a planted table row.
- [ ] No false alarm: the test files that write most (graph, install, belt) pass with the audit on.
- [ ] The audit adds no measurable time to a small test file (numbers in the PR).
- [ ] `git grep` finds no text that names only `unit`, or `unit` and `pr-checklist`, as the required checks.

## Files
- `tests/tree_audit.py`, `tests/conftest.py`, `tests/test_tree_audit.py`, `tests/test_rule_enforcers.py`, `docs/rule-enforcers.md`, `README.md`, one sentence in `AGENTS.md`

## Out of scope
- The flaky belt tests of #680, and the managed rules block in AGENTS.md.

## Decisions
- none beyond those the gate asks for.
