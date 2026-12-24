# Ticket 830-findings-data: Keep every review finding and recover the lost ones

issue: none
branch: none

## Goal
No review finding is lost between the reviewer and the dataset, and the lost ones are recovered (#830).

## Requirements
1. A command (`apipe review comment`, or a better place next to the present review commands; say why) reads a reviewer's report from a file and writes the comment text: verdict, full head, the report's evidence and the `json findings` block unchanged. It prints or writes a file; it does not post, so the session still uses `gh`. It uses the present parser and vocabulary in review_findings.py.
2. It refuses a report without a block, with an invalid block, with contradicting verdict lines, or whose head differs from the one given with `--head`. An empty list is valid.
3. The planner role text says to post verdicts with it. The rendered role files are the owner's: report the needed command instead of writing them. If a test then fails, choose a place for the instruction that needs no rendering (docs, and AGENTS.md outside the generated block) and say so.
4. The recovered findings go into `data/review-findings/` in the present schema, marked as recovered from the session log, with PR number and round found through the head SHA. No duplicates of harvested findings. A head that cannot be mapped is listed, not guessed. Only text about this public repository goes in: no local paths with user names, e-mail addresses, tokens or session ids.
5. The harvester runs for PRs after 268, and a check lists verdict comments without a block since a date.
6. The pattern report in docs/review-findings.md gets a second, dated section from the whole dataset, with its limits: labels by the reviewers, no second reader, attribution to the worker possibly by default.

## Acceptance
- [ ] Tests, failing first: a good report, each refusal, a report with extra text and with Windows line endings, the same output for the same input.
- [ ] A test over the committed dataset: schema valid, no duplicate ids, no private text (user paths, e-mail addresses).
- [ ] Two harvests in a row give the same files.
- [ ] The whole `unit` selection passes; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/review_findings.py, cli.py, scripts/harvest_review_findings.py, data/review-findings/, docs/review-findings.md, src/agentic_pipeline/agent_roles_data/planner.md, tests

## Out of scope
- `apipe report patterns`, the analyst, changes to the vocabulary.

## Decisions
Check `decisions_list` for the changed paths.
