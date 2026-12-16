# Ticket 483-doc-stale-ready: doc-stale: re-stamp stale docs and prove the drift check

issue: #483
branch: claude/483-doc-stale-ready

## Goal
Make `scripts/doc-stale.py` ready to become a CI gate (#483) without touching the manifest: every doc passes today, and a test proves the check fails on drift and passes after a re-stamp. Adding it to `.apipe/pipeline.yaml` `gates:` stays the owner's decision.

## Requirements
1. Run `uv run python scripts/doc-stale.py docs` (read the script for its real CLI). For each stale doc: if the doc still describes the code correctly, re-stamp it with the script's `--stamp` option; if the doc is wrong, fix the text and then stamp. List each doc and which you did in the PR body. Do not stamp a doc you have not read against its covered files.
2. `docs/decisions/` records (no `covers:`) are exempt; if the script does not already skip them, add the exemption.
3. Test (new or existing tests/test_doc_stale.py): in a tmp repo, a doc covering a file passes; changing the covered file without a re-stamp fails; `--stamp` makes it pass again.
4. Do not edit `.apipe/pipeline.yaml` or `.github/workflows/pipeline.yml`. In the PR body, give the exact `gates:` entry the owner would add.

## Acceptance
- [ ] `uv run python scripts/doc-stale.py docs` exits 0 on the branch (show output).
- [ ] The drift/re-stamp test passes in WSL via wsl_pytest.
- [ ] The PR body lists every re-stamped or fixed doc, and the proposed gates entry.

## Files
- docs/** (stamps and fixes)
- scripts/doc-stale.py (exemption only, if needed)
- tests/test_doc_stale.py

## Out of scope
The manifest and generated workflow.

## Decisions
- Run the decision-citation gate and cite what it names.
