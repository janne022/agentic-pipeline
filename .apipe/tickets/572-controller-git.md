# Ticket 572-controller-git: Controller: one hardened way to call git for every check

issue: #572
branch: claude/572-controller-git

## Goal
Every check of the controller that reads git sees the real commits (#572). Today only the repair check of #571 ignores `refs/replace`, grafts and inherited `GIT_*` variables; the check for weakened tests and the check that the source is current can be shown other content.

## Requirements
1. One small shared helper runs git for the controller's checks: no shell, `--no-replace-objects`, grafts off, and an environment without the variables that redirect the repository, its objects, index, refs or diff options (`GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_NAMESPACE`, `GIT_REPLACE_REF_BASE`, `GIT_SHALLOW_FILE`, `GIT_EXTERNAL_DIFF`, `GIT_DIFF_OPTS`, the `GIT_*_PATHSPECS` variables, and others that you find in git's documentation with the same effect).
2. Used by: `_git_source_is_current` and `_repair_git` in `_controller_base.py`, both places in `_controller_dispatch.py`, the one in `_controller_verification.py`, `diff_findings` in `protected_set.py` and `correction_diff_hash` in `test_correction.py`, together with the reads in `gitdiff.py` that these two use. The PR body has a table of every git call in these files: uses the helper, or why not.
3. `gitdiff.py` is vendored in `.apipe/pipeline/` and also used by the CI gates. Change it only if a caller can pass the options without changing what the CI gates do, keep both copies the same, and do not change the manifest.
4. Supported setups, the same for all checks: `safe.directory` that comes from `GIT_CONFIG_COUNT`/`GIT_CONFIG_KEY_n`/`GIT_CONFIG_VALUE_n` or `GIT_CONFIG_GLOBAL`/`GIT_CONFIG_SYSTEM` keeps working (these variables are not dropped), and a canonical worktree that is a sub-directory of a repository is accepted (no `GIT_CEILING_DIRECTORIES`), as before #571. The paths of a repair stay relative to the root of the repository.
5. The hash of a repair does not depend on attributes: `-diff`, `binary`, `diff=`, `text`, `eol` in `.gitattributes` or `info/attributes` (for example with `--text`). Nor on configuration from any source in item 4. Hashes in older journal events stay as recorded.
6. `correction_diff_hash` keeps its value for ordinary changes: approved corrections that are already recorded stay valid (test with a hash fixed in the test).
7. Nothing else changes: error codes, precedence, messages, the order of the checks. A git that cannot be read fails closed, as today.

## Acceptance
- [ ] Failing first: with a replace ref on the head or base commit, a weakened protected test is still found, and a changed source is still seen as not current (tests).
- [ ] The same for an inherited `GIT_DIR` and `GIT_INDEX_FILE` (tests).
- [ ] The hash of a repair is the same with and without the attributes and settings of requirement 5 (test).
- [ ] A worktree in a sub-directory and a `safe.directory` from the environment work (tests; the second may use `GIT_TEST_ASSUME_DIFFERENT_OWNER=1` if the installed git supports it).
- [ ] The controller, protected-set, correction and gitdiff tests pass in WSL, and `tests/test_repair_claims.py` also on native Windows.

## Files
- src/agentic_pipeline/_controller_base.py, _controller_dispatch.py, _controller_verification.py, protected_set.py, test_correction.py, a small new module for the helper if that is cleanest, gitdiff.py with its vendored copy only under requirement 3, docs where a statement changes, tests

## Out of scope
Git calls outside these files (guard, runner, graph, gates in CI), the repair budget, `.feature` files.

## Decisions
- Run the decision-citation gate and cite whatever it names.
