# Ticket 648-strict-verdict: Belt qa: strict VERDICT parsing

issue: #648
branch: claude/648-strict-verdict

## Goal
Belt qa: strict VERDICT parsing (#648).

## Requirements
1. Ignore VERDICT and HEAD lines inside fenced code blocks.
2. The value must end the line: `^VERDICT:\s*(APPROVE|REQUEST_CHANGES|CANNOT_JUDGE)\s*$`, case-sensitive.
3. Keep the existing rules: exactly one distinct verdict, and HEAD equal to the requested head.

## Acceptance
- [ ] Negative tests: the fenced, lowercase, `APPROVE with caveats` and `APPROVE-ish` cases are all non-approvals, each with a defect that names the reason.
- [ ] The existing parse_review tests still pass.

## Out of scope
Other belt follow-ups (#646, #647, #648 are separate PRs); the live run (#470).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
