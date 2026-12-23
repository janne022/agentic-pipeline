# Ticket 475-triage-refusal: apipe ticket refuses triage drafts; rules without an enforcer become guidance

issue: none
branch: none

## Goal
`apipe ticket new` refuses an issue that carries a hold label such as `triage`, and rules without an enforcer are guidance, not rules (#475, owner decision of 23 December 2026).

## Requirements
1. `apipe ticket new` reads the labels of its issue: `--issue` when given, otherwise the leading number of the ticket id (`475-triage-refusal` is issue 475). With a label from the `hold:` list of `.apipe/labels.yaml` it writes nothing, exits non-zero and names the issue, the label and who removes it. `--force` does not override this.
2. Without an issue number there is no lookup. When the labels cannot be read (no `gh`, offline, no such issue, no remote, no labels file) the ticket is written and one warning on stderr says that the check did not run and why. The `gh` call has a time limit through the existing helper.
3. The rules table in docs/rule-enforcers.md names the new check as the enforcer of the triage rule, and its existence check covers it.
4. The rules listed under "Owner decisions" in #475 without an enforcer, except triage drafts and vendored allow markers, move from rules to guidance in AGENTS.md and docs/rule-enforcers.md. The wording says that they are guidance; useful content is not deleted. No rule that has an enforcer changes. The vendored-marker row stays open with a link to #475.
5. The small fix of #475: the check of the table also sees sentences with `always`, `should`, `ensure`, `avoid` and `prefer`; the document states the limit of the check.
6. Where the same rules text is shipped to targets (the "Pipeline rules" block), source and copies stay equal through the existing generator.

## Acceptance
- [ ] Tests with a fake `gh`: hold label refused (also with `--force`, also with the number only in the id), no hold label written, every unreadable case written with one warning, no lookup without a number.
- [ ] A test shows that a refused ticket leaves no file.
- [ ] The table check fails for an unlisted sentence with each new marker word.
- [ ] `wsl_pytest tests -k "ticket or rule_enforcer or label or gh_timeouts or docclaims or doc_stale or install" -m "not slow"` passes; tests/test_architecture.py, tests/test_lint.py, tests/test_types.py pass.
- [ ] docs/tickets.md describes the refusal and the warning; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/tickets.py, AGENTS.md, docs/rule-enforcers.md, docs/tickets.md, the table check and its tests, the source of the shipped rules block

## Out of scope
- The gate for allow markers in vendored directories, `.apipe/pipeline.yaml`, `.claude/**`, install_claude.py (open PR #806).

## Decisions
Check `decisions_list` for the changed paths.
