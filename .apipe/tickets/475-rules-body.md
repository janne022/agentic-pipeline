# Ticket 475-rules-body: Installed rules text matches what is enforced

issue: none
branch: none

## Goal
The shared "Pipeline rules" block calls something a rule only when a hook, a gate or CI enforces it; the rest is worded as guidance (#475, owner decision of 23 December 2026: enforce two rules, the rest becomes guidance).

## Requirements
1. `RULES_BODY` in install_claude.py separates enforced rules from guidance. Guidance, unless you find an enforcer: work in a worktree, independent review by another agent, merge bar, round limit, one concern per PR, checkable acceptance items, base on the default branch, graph and decision tools, how to run a gate.
2. No content is lost: every sentence of today's block stays as a rule or as guidance. The wording does not invite skipping it.
3. The block in AGENTS.md is regenerated from `RULES_BODY`, never edited by hand. An installed older block is updated by the normal install path; the doctor reports it as today.
4. docs/rule-enforcers.md matches: enforced rules name an existing enforcer, guidance is listed as guidance.
5. The guidance check in tests/test_rule_enforcers.py rejects a quote that is listed both as a rule and as guidance (from the review of #813).

## Acceptance
- [ ] A test fails when a sentence in the rules part of the block has no enforcer row, and when a quote is listed as both.
- [ ] A test shows that an install over the old block replaces it and keeps the user's text around it.
- [ ] The role files and skills that quote the block still match; `wsl_pytest tests -k "install or rule or agent_roles or skill"` and the whole `unit` selection pass.
- [ ] `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/install_claude.py, AGENTS.md (generated block), docs/rule-enforcers.md, tests/test_rule_enforcers.py, tests/test_install_claude.py

## Out of scope
- The gate against allow markers in vendored directories (it needs the owner's approval for the `gates:` block); the ticket follow-ups in `tickets.py`; files under `.claude/`.

## Decisions
Check `decisions_list` for the changed paths.
