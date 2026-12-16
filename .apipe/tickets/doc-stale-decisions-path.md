# Ticket doc-stale-decisions-path: doc-stale: exempt only docs/decisions records

issue: #483
branch: claude/doc-stale-decisions-path

## Goal
Tighten the decision-record exemption added in PR #707: `scripts/doc-stale.py` `_is_decision_record` exempts any file with a `decisions` directory anywhere in its path; the PR promised only `docs/decisions/`.

## Requirements
1. `_is_decision_record(path)` is true only when the path, relative to the docs root the script was given (or the repo root), is directly under `docs/decisions/` (or `<root>/decisions/` when the root passed is `docs`). Read how the script receives paths and pick the right anchor.
2. Tests in tests/test_doc_stale.py: a file at `docs/decisions/x.md` without covers is exempt; a file at `docs/guide/decisions/x.md` (or `docs/other/decisions/x.md`) without covers is NOFILES, not exempt.
3. `uv run python scripts/doc-stale.py docs` gives the same counts as before (the real tree has only docs/decisions).

## Acceptance
- [ ] The two tests pass: `wsl_pytest tests/test_doc_stale.py`.
- [ ] The doc-stale summary counts on the repo are unchanged (show before/after).

## Files
- scripts/doc-stale.py
- tests/test_doc_stale.py

## Out of scope
The NOFILES policy and the gate (owner).

## Decisions
- Run the decision-citation gate and cite what it names.
