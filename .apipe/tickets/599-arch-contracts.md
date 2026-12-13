# Ticket 599-arch-contracts: Architecture contracts for this repository

issue: #599
branch: claude/599-arch-contracts

## Goal
This repository's layers and forbidden imports are written as contracts and checked in the required `unit` job, instead of living in prose and review (#599, milestone v0.5.0).

## Requirements
1. The layers and forbidden imports above (and any others found by reading the import graph: `apipe graph query imports`) are written as contracts in one place, with a short reason each: an `[tool.importlinter]` section in `pyproject.toml` (import-linter: `layers`, `forbidden` and `independence` contracts) or an equivalent check built on the repository's own graph. Choose and state why; the choice must run offline in under 10 s.
2. Banned calls as lint rules where an import contract cannot say it: for example `subprocess.run`/`Popen` outside `_controller_git` in the controller modules, `os.system` anywhere, `shell=True` anywhere. Use ruff's `flake8-tidy-imports` banned-api (`[tool.ruff.lint.flake8-tidy-imports.banned-api]`) with per-file exceptions, or a test.
3. The check runs inside the required `unit` job, as a test (`tests/test_architecture.py`) that invokes the checker, so no manifest `gates:` change is needed. Moving it to its own gate later is an owner decision.
4. Existing violations are fixed in this PR, or listed as explicit, commented exceptions with an issue each. No blanket ignore.
5. `docs/rule-enforcers.md` lists the contracts as enforcers (`test:tests/test_architecture.py::...`), and `AGENTS.md` gets one sentence pointing to the contracts instead of describing the layers in prose.

## Acceptance
- [ ] `uv run pytest -q tests/test_architecture.py` passes on the PR head and fails on a deliberate breach (a test row that imports the controller from the guard in a temporary module, or the checker run on a fixture).
- [ ] The contract file lists each layer with its reason; the exceptions each name an issue.
- [ ] `tests/test_rule_enforcers.py` passes with the new rows.

## Files
- pyproject.toml (contract and lint config), uv.lock (if a dev dependency is added), tests/test_architecture.py, docs/rule-enforcers.md, AGENTS.md (one sentence), the modules that need a fix

## Out of scope
A general lint or type-check rule set (#600), contracts for target repositories (#601), manifest `gates:` changes.

## Decisions
- Run the decision-citation gate and cite whatever it names.
