# Ticket 483-docs-gate: Gate for documents that no longer match the code

issue: none
branch: none

## Goal
CI fails when a document no longer matches the code it covers (#483). The owner approved the change to the `gates:` block for this one gate on 23 December 2026 (comment on #483).

## Requirements
1. Add one gate to `.apipe/pipeline.yaml` that runs `scripts/doc-stale.py docs`, on the light runner labels, and regenerate `.github/workflows/pipeline.yml` with `PYTHONUTF8=1 uv run apipe ci-template --repo .`. Change nothing else in the `gates:` block.
2. The gate is not added to the required checks of the ruleset; that is a repository setting.
3. For every document that is stale, unpinned, broken or without `covers:` today: read it against the code. Correct what is wrong, then stamp it. Do not stamp a document that you did not read. `docs/decisions/` stays exempt.
4. A `covers:` list that is so wide that every PR makes the document stale is narrowed to the files the document really describes. Say in the PR which ones and why.
5. The failure output names the document, the changed files and the command that stamps it after review.
6. Line endings do not change a fingerprint between Windows and Linux.

## Acceptance
- [ ] `uv run python scripts/doc-stale.py docs` exits 0 on Windows and in WSL.
- [ ] Tests: the gate fails when a covered file changes without a new stamp, passes after `--stamp`, and gives the same result with CRLF and LF.
- [ ] `pipeline.yml` equals the output of `apipe ci-template`.
- [ ] The PR has a table: document, what was wrong, corrected or only stamped.
- [ ] `wsl_pytest tests -k "doc_stale or doc or citemplate or manifest or rule_enforcers" -m "not slow"` passes.

## Files
- .apipe/pipeline.yaml, .github/workflows/pipeline.yml (generated), scripts/doc-stale.py, docs, tests, docs/rule-enforcers.md if a row names the check

## Out of scope
- Other gates, the rules of #475.

## Decisions
Check `decisions_list` for the changed paths.
