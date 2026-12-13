# Ticket 602-enforced-by: Decisions name their enforcer

issue: #602
branch: claude/602-enforced-by

## Goal
Every accepted decision record names what enforces it, and the decisions compiler checks that the enforcer exists (#602).

## Requirements
1. Decision records (`docs/decisions/*.md`, compiled into `.apipe/decisions.json` by the decisions compiler: find it, e.g. `apipe decisions compile` / `decisions.py`) accept `enforced_by:` in the front matter: a non-empty list of typed forms. Reuse the parser and existence check of `docs/rule-enforcers.md` / `tests/test_rule_enforcers.py` (`gate:`, `test:`, `code:`, `hook:`, `ci:`); move the shared check into `src/` if it lives only in the test, and keep `tests/test_rule_enforcers.py` working on it. Add `lint:<tool>:<rule>` (tool `ruff` or `mypy`; for ruff the rule code must be selected in `[tool.ruff]` of pyproject.toml, for mypy the setting/module must be configured), `contract:<name>` (a contract that exists in `[tool.apipe.architecture]` of pyproject.toml; state how contracts are named there; a manifest `architecture:` section does not exist yet, #601) and `none:#<n>` (an issue reference, not checked online).
2. The compiler rejects unknown forms and enforcers that do not exist, with a message naming the record, the entry and why. Every `accepted` record must carry `enforced_by`; the compiler fails otherwise (all existing accepted records get the field in this PR, so "new" and "all" coincide). Records of other statuses may carry it and are validated if they do.
3. `.apipe/decisions.json` carries the field (regenerate it with the compiler; do not hand-edit), `apipe decisions list`/`get` show it, and `doctor` reports an accepted decision without it (for a target repository whose compiled json predates the field).
4. Each accepted record in `docs/decisions/` gets a truthful `enforced_by`: name the real gate/test/code that enforces it; where nothing does, `none:#<issue>` with a new issue (open it with `gh issue create`, label as other follow-ups, milestone v0.5.0 is NOT required) — do not invent an enforcer. List the mapping in the PR body.
5. Role guidance: `src/agentic_pipeline/agent_roles_data/planner.md` and `spec-verifier.md` (find the real paths): a plan that introduces a structural rule names its enforcer (lint rule, contract, test) and the acceptance includes it; spec-verifier flags a structural rule without one. Do NOT write `.claude/agents/**` (guard-protected); put the owner's render command in the PR body.
6. Docs: `docs/rule-enforcers.md` and the decision template explain the field.
7. The `decision-citation` gate and the vendored `.apipe/pipeline/` copy keep working with records that carry the field (if the vendored copy parses records, it must tolerate the field; do not otherwise change gate behaviour).

## Acceptance
- [ ] Tests: the compiler accepts each valid form; rejects an unknown form, a missing test/file, a ruff rule not selected, a contract not defined, and an accepted record without the field.
- [ ] Every accepted record in `docs/decisions/` has `enforced_by`, and `.apipe/decisions.json` is regenerated (a test or the existing freshness check fails if it is stale).
- [ ] Role guidance diff for planner and spec-verifier; render command for the owner in the PR body.
- [ ] `tests/test_rule_enforcers.py`, the decisions tests and the decision-citation gate tests pass in WSL.

## Files
- the decisions compiler and its CLI, `src/agentic_pipeline/doctor*` (the check), docs/decisions/*.md, .apipe/decisions.json, agent_roles_data planner/spec-verifier, docs/rule-enforcers.md, tests

## Out of scope
The manifest `architecture:` section and gate (#601), changing which decisions exist, `.claude/agents/**`.

## Decisions
- Run the decision-citation gate and cite whatever it names.
