# Ticket 592-checker-argsfile: Guard walker: checker directories from args files and environment

issue: #592
branch: claude/592-checker-argsfile

## Goal
A checker whose directories are named outside its command-line options (args file, environment) counts as a command that may make directories, so a later cd into such a directory is not located wrongly (#592).

## Requirements
1. In `src/agentic_pipeline/guard_adapter.py`, a checker on `_NO_DIRECTORIES` with an `@`-argument (pytest args file), or run with `PYTEST_ADDOPTS` (or another tool's option variable, e.g. `RUFF_CACHE_DIR`, `MYPY_CACHE_DIR`) assigned in front of it, exported or set earlier in the same command text, counts as a command that may make directories, like a checker with a non-allowlisted option since #588.
2. Config files: decide whether the guard reads them (pytest `addopts`/`cache_dir` in pytest.ini, pyproject.toml, tox.ini, setup.cfg; ruff `cache-dir`; mypy `cache_dir`) or states the limit. If the decision is to read them: a checker run in a directory whose config sets a directory option counts as may-make; reading must be bounded and a read error is a refusal. State the decision and its reason in `docs/install-claude.md`.
3. An environment variable already set outside the command (the agent's environment) cannot be seen from the command text; the hook can read `os.environ`: if `PYTEST_ADDOPTS` (or the others) is set in the hook's environment, pytest counts as may-make. State it in the docs.
4. No command gives a wrong directory; no row of `main` changes.

## Acceptance
- [ ] Failing first: rows for `pytest @args && cd X && <push>`, `PYTEST_ADDOPTS=--basetemp=X pytest; cd X; <push>`, `export PYTEST_ADDOPTS=...; pytest; cd X; <push>` refused (or located right), failing on main.
- [ ] The real-bash probe (`run` + `compare` main against the head, seeds 1-12 and 13-30) shows 0 wrong and no new refusal outside these shapes; the numbers in the PR body.

## Files
- src/agentic_pipeline/guard_adapter.py, tests/test_guard_push_directory.py, docs/install-claude.md

## Out of scope
`guard_plugin.py` (#590 changes it), other guard rules.

## Decisions
- Run the decision-citation gate and cite whatever it names.
