# Ticket 608-controller-popen: Controller verification runner without an architecture exception

issue: #608
branch: claude/608-controller-popen

## Goal
The controller's verification runner no longer needs an architecture exception for calling `subprocess.Popen` itself (#608).

## Requirements
1. Find the exception for `_controller_verification` in `[tool.apipe.architecture]` of pyproject.toml and the contract it excepts (from #599, `controller-git-through-one-module` or a subprocess contract). Read tests/test_architecture.py for how contracts and exceptions work.
2. Decide by the contract's intent, and state the choice in the PR body:
   (a) if the contract means "controller modules run git only through `_controller_git.py`" and the verification runner runs arbitrary verification commands (not git), move the process-group-killing runner (#370) into one shared process module (e.g. `src/agentic_pipeline/_process.py` or an existing one: look for one first) that the contract allows, and have `_controller_verification` call it; or
   (b) if moving it would only rename the exception, narrow the contract instead so that it names what it really forbids (e.g. git invocations), with a test that a git call through Popen in a controller module still fails.
   Prefer (a) unless it is clearly worse; either way remove the exception for #608 from pyproject.toml.
3. Behaviour unchanged: the process-group kill on timeout, the output capture, the encoding and the exit codes stay as on main; the #370 tests pass unchanged.
4. The lint/type ratchet (tests/test_lint.py, tests/test_types.py) does not grow; if the moved code lands in a mypy-strict module it must type-check.

## Acceptance
- [ ] The #608 exception is gone from pyproject.toml and tests/test_architecture.py passes on the real tree.
- [ ] A test shows the contract still catches a new direct `subprocess.Popen`/`subprocess.run` of git (or the forbidden thing) in a controller module (a fixture tree, as the existing architecture tests do).
- [ ] The #370 verification-runner tests and the controller tests pass in WSL (name them in the report).

## Files
- src/agentic_pipeline/_controller_verification.py, a shared process module, pyproject.toml (`[tool.apipe.architecture]`), tests

## Out of scope
Other exceptions (#605, #606, #607, #609), the runner's behaviour.

## Decisions
- Run the decision-citation gate and cite whatever it names.
