# Ticket 469-label-ci: CI labels pull requests

issue: none
branch: none

## Goal
CI labels a pull request; no agent has to remember it (#469, owner decision of 23 December 2026).

## Requirements
1. A small workflow of its own (not the generated `pipeline.yml`) runs `apipe labels apply --pr <n> --apply` when a PR is opened, reopened, edited, pushed to or marked ready.
2. It has a write token, so it never runs code from the PR: it checks out the default branch and reads the PR through the API only. The PR title, body and branch name never reach a shell as text. It runs only for PRs from this repository, not from forks, on the self-hosted labels the other light jobs use.
3. Least permissions: what labelling needs and nothing more. No secrets. Actions pinned the way the other workflows pin them.
4. It keeps labels that a person added, a second run changes nothing, and it cannot trigger itself in a loop. Concurrency per PR, with a short timeout. It is not a required check.
5. The rule in AGENTS.md that agents run the command after opening a PR goes away; one line says that CI does it. Update `docs/rule-enforcers.md`, `docs/labels.md` and any role text source that names the command. Do not touch the rendered role files; if a role source must change, stop and report it.

## Acceptance
- [ ] Tests check the workflow file: triggers, permissions, the fork condition, checkout of the default branch, no PR text in a `run:` script.
- [ ] A test shows that a second run changes nothing and that a label added by hand stays.
- [ ] `wsl_pytest tests -k "label or workflow or rule_enforcers or citemplate or agents_md" -m "not slow"` passes.

## Files
- .github/workflows/labels.yml (new), AGENTS.md, docs/labels.md, docs/rule-enforcers.md, tests

## Out of scope
- The other rules of #475, `.apipe/pipeline.yaml`.

## Decisions
Check `decisions_list` for the changed paths.
