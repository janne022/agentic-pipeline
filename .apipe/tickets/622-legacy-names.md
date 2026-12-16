# Ticket 622-legacy-names: Test that legacy project names do not return

issue: #622
branch: claude/622-legacy-names

## Goal
A test fails when a legacy name of the pre-rename project (hpipe*, HPIPE_*, hermes_pipeline, hermes-pipeline, `.hermes/` paths that are not the ~/.hermes runtime) reappears in src/, docs/, skills/ or the top-level docs, enforcing the accepted decision `agentic-pipeline-rename` (#622).

## Requirements
1. New test `tests/test_legacy_names.py` scans tracked text files under src/, docs/, skills/, scripts/, AGENTS.md, CLAUDE.md, README*, NORTH-STAR.md (use `git ls-files`) for the legacy name patterns (case-insensitive where sensible: `hpipe`, `HPIPE_`, `hermes_pipeline`, `hermes-pipeline`).
2. A small explicit allow list (path + reason) for legitimate history (CHANGELOG/patch notes, decision records that describe the rename, the runner name `hermes-d-wsl-*` and the WSL distro `hermes-runner` / ~/.hermes runtime names, vendored code). Each allow-list entry must match at least once (a stale entry fails the test).
3. Fix any real current occurrence the test finds (rename), or allow-list it with a reason if it is history.
4. Update `.apipe/decisions.json` `agentic-pipeline-rename` `enforced_by` from `none:#622` to the test id, if that field exists in that form (do not touch other records).

## Acceptance
- [ ] The test passes on the branch and fails when a legacy name is inserted into a src file (show with a temporary edit or a parametrised self-test on a tmp tree).
- [ ] A stale allow-list entry fails the test (tested).
- [ ] `tests/test_legacy_names.py tests/test_decisions*.py` pass in WSL via wsl_pytest.

## Files
- tests/test_legacy_names.py
- .apipe/decisions.json (enforced_by only)
- any file with a real legacy occurrence

## Out of scope
Renaming the runner labels or the WSL distro.

## Decisions
- Cite `agentic-pipeline-rename` and any other the decision-citation gate names.
