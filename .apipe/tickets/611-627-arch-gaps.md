# Ticket 611-627-arch-gaps: Architecture checker: aliases, star and dynamic imports, kwargs shell, controller git via runner

issue: #611
branch: claude/611-627-arch-gaps

## Goal
The repository's own architecture checker (`tests/test_architecture.py`, `[tool.apipe.architecture]`) closes its known blind spots or names them as checked limits (#611, #627).

## Requirements
1. Assignment aliases and star imports (from the #610 review): `sp = subprocess`, `run = subprocess.run`, and `from subprocess import *` in a module covered by a banned-call contract are detected: the alias resolves like an import alias; a star import of a banned module is itself a violation (fail, with a message). Tests for each.
2. Dynamic imports (#611): `importlib.import_module(...)` and `__import__(...)` are banned in `src/agentic_pipeline/**` except in modules named in a new contract's allowlist (find the current users with Grep; each allowed module with a `why`). A test that a new dynamic import in another module fails.
3. `shell=True` via `**kwargs` or a variable (#611): a call to a subprocess function with `**<name>` or `shell=<non-literal>` in a module covered by `no-shell-true` is a violation unless the value is provably `False` (literal); test it. If this produces findings on the real tree, either fix them or add exceptions with an issue each (prefer fixing when trivial).
4. Controller git through the shared runner (#627): a controller module (`controller`, `_controller_*`, except `_controller_git`) that calls `process_supervisor.run_group_with_timeout`, `ProcessSupervisor.run_isolated` (or any function of `process_supervisor` that starts a process; find them) with an argv whose first element is the literal `"git"` is a violation of `controller-git-through-one-module`. Test with a fixture. Also a test asserting the live pyproject contract `controller-git-through-one-module` exists, bans direct subprocess calls in controller modules, and has no exception for `_controller_verification`.
5. Document every remaining limit in the contract docs (the existing docs section for `[tool.apipe.architecture]`, find it: docs/rule-enforcers.md or docs/architecture-contracts.md if present).
6. The checker on the real tree passes (with any new exceptions listed in the PR body).

## Acceptance
- [ ] A fixture test per new detection (assignment alias, star import, dynamic import, `**kwargs`/variable shell, controller git through the runner) fails on `main`'s checker and passes the real tree.
- [ ] tests/test_architecture.py, tests/test_lint.py, tests/test_types.py pass in WSL; runtime of test_architecture stays under 15 s.

## Files
- tests/test_architecture.py, pyproject.toml (`[tool.apipe.architecture]`), docs, src/ only for trivial fixes

## Out of scope
The target-repository architecture gate (`archgate.py`, PR #632), #609's design decision (leave its exception).

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
