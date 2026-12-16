# Ticket 609-runner-shell: Settle shell=True in runner.py

issue: #609
branch: claude/609-runner-shell

## Goal
Decide and settle `shell=True` in `src/agentic_pipeline/runner.py` (#609): the four calls that run gate and check commands from `.apipe/pipeline.yaml`.

## Requirements
1. Read how manifest commands are written (strings in `.apipe/pipeline.yaml`, `docs/`, ci-template). If every manifest command is a plain command line written by the repo operator, keep `shell=True` by design: document it at each call with a one-line reason (operator-written manifest text, same trust as the workflow file), and keep or narrow the `no-shell-true` exceptions in pyproject.toml so each names the reason/issue. If commands can be converted to argv without breaking any existing manifest (no pipes, `&&`, redirects, env assignments in real manifests), convert with `shlex.split` and remove the exceptions instead. State which and why in the PR body.
2. Whatever the choice, a command string from anywhere other than the manifest (e.g. PR text, issue text) must never reach these calls: check and state it.

## Acceptance
- [ ] The `no-shell-true` check passes, with exceptions removed or each one documented with a reason.
- [ ] runner tests pass in WSL via wsl_pytest (`-k "runner or gate or shell"`), and `.apipe/pipeline.yaml`'s gates still run (run one gate locally via run_gate.py, e.g. secrets).

## Files
- src/agentic_pipeline/runner.py
- pyproject.toml (exceptions only)
- tests if behaviour changes

## Out of scope
Changing the manifest format.

## Decisions
- Run the decision-citation gate and cite what it names.
