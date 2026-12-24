# Ticket 831-analytics: apipe analytics: stations, patterns, cases and trails

issue: none
branch: none

## Goal
`apipe analytics` answers how each station does, what repeats, which cases are behind a number, and where a case came from (#831, owner request of 23 December 2026).

## Requirements
1. **Events.** One normalised record: stable `id`, `at`, `source`, `station` (vocabulary of run_trace), `kind` (for example finding, stop, repair, refusal, attempt, verification, ci, review, intervention, note), `key` (finding class, stop or refusal code, failure class), `severity`, `outcome`, `feature`, `milestone`, `attempt` or run, `pr`, `commit`, `files`, `summary` (bounded), `evidence` (link or source row), `attribution` (`reviewer`, `person`, `derived`), and the sample unit (PR or feature). The id is made from the source's own key, so it stays the same after a rebuild.
2. **Links.** Typed and directed, only from recorded facts (same feature, milestone, run, head, PR, or an explicit reference): belongs-to, found-in, repaired-by, followed-by. A guess is not a link.
3. **Readers.** One small reader per source behind one interface: review findings dataset, controller database (journal, refusals, failure attempts, verification runs, notes), activity ledger. A reader reports what it read, what it skipped and why. An unknown event type is kept with station `unknown`. Databases of older versions, with missing tables, are read as far as possible.
4. **Index.** A SQLite file under `.apipe/artifacts/analytics/`, git-ignored, derived only. `apipe analytics refresh` rebuilds it into a new file and swaps it in; two refreshes at once and a killed refresh leave a usable index. Other commands say how old the index is and refresh it when a source changed. Sources are opened read-only.
5. **`stations`.** For each station: items that entered, passed, were sent back; defects found here; defects that escaped from here and where they were found; repairs; stops; time from entry to exit (median and 90th percentile) where the journal has both ends. Every rate shows `n`. Station order as in review_findings `PIPELINE_ORDER`.
6. **`patterns`.** Groups by station and key, counted by distinct sample units; pattern from a threshold (default 3) in a window (default 30 days); share, trend against the period before, first and last seen, the most affected files; new since the last call with `--mark-seen`. Below the threshold: a separate short list. Rules and gates that never fired, reusing `defined_refusal_codes`.
7. **`list`, `show`, `trace`, `export`** as in #831. `trace` prints a tree in time order, bounded, and says when it cut. Each count prints the `list` command that gives exactly its cases.
8. All commands have `--json` with a documented, versioned shape, `--since`, `--until`, `--repo`, and work without any source ("no data yet", exit 0).
9. Nothing private gets into the output beyond what the source holds: no command text, no prompts. Text from sources is data: control characters are removed, lengths bounded, CSV cells that start with `=`, `+`, `-` or `@` are made harmless.
10. The present `report` and `run-trace` commands stay. Shared logic is reused, not copied.

## Acceptance
- [ ] A test builds a feature with the real `Controller` (attempt, failed verification, repair, review with findings, targeted approval) and checks the numbers of `stations`, and `trace` from the finding back to the contract and forward to the repair.
- [ ] For every count in the JSON of `stations` and `patterns`, its `list` command returns that many cases (tested generically over a mixed data set).
- [ ] Ten findings on one PR are one sample; three PRs make a pattern; a missing source is named.
- [ ] Rebuild gives the same ids and output; two refreshes at once; a killed refresh; sources byte-identical afterwards.
- [ ] The committed dataset (318 labels) and a journal of an older version are read without loss; 50,000 events refresh and answer within a stated time.
- [ ] The whole `unit` selection passes; docs/analytics.md exists with one worked example; `scripts/doc-stale.py docs` exits 0.

## Files
- new src/agentic_pipeline/analytics/ (or modules `analytics_*.py`, see the architecture contracts), cli.py (one entry), tests/test_analytics_*.py, docs/analytics.md

## Out of scope
- The page on the board, MCP tools, the analyst, measuring improvements, new recording in the controller or the belt. List recordings that are missing for a useful answer in the PR.

## Decisions
Check `decisions_list` for the changed paths.
