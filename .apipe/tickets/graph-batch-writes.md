# Ticket graph-batch-writes: Graph builds write their rows in batches

issue: none
branch: claude/graph-batch-writes

## Goal
A graph build writes its rows to DuckDB in batches. A full build of a 514-file repo took about 600 s on Windows, and the first graph build in the test suite takes about 9 minutes on Linux. Measured in #561: 1,491 edge rows took 69 s as one statement per row and 0.2 s as text batches. The stored result stays the same.

## Requirements
1. Measure first. Profile one full DuckDB build of a repo of about 100 files and report the time per phase (parsing, deletes, node, edge and file inserts, doc edges, declared features, history, state file). Change only what costs time. If the writes are not the main cost, stop and report it.
2. One helper in `repo_graph/store.py` inserts rows for any table, generalised from `_insert_edge_rows` (#561), and the other writers use it: `_upsert_file_rows`, `_replace_doc_edges`, `_replace_declared`, `record_history`. A batch is limited by rows and by text size (`facts_json` can be large). SQLite keeps parameters.
3. Text statements stay safe. All values pass `_sql_literal`. A row that cannot be written as text (a string with NUL, a float that is not finite, any type other than str, int, float, bool, None) goes in with bound parameters, so that what can be stored today can still be stored, and what fails today fails with the same error class.
4. Deletes: a full rebuild has just emptied the tables, so it does not look up and delete per file. An incremental build deletes the same rows as today, in batches if that is measurably faster.
5. Order matters today: each file's delete comes directly before its inserts, so the delete for file B also removes edges to B that file A has just inserted in the same build, and node ids are unique. Find out whether the stored result depends on this order. The new code gives the same rows as `main` for full and incremental builds. If you find a case where `main` loses a row that a full rebuild has, keep the behaviour of `main`, add no fix, and report the case.
6. A build that fails half-way leaves a store that is no worse than today: the next build must repair it or refuse it as today. Say in the PR what happens if a batch fails, with a test that makes one batch raise.
7. No new dependency, and no change to the schema, the store format, the state file or the query results.

## Acceptance
- [ ] The PR gives the times per phase before and after, for the same repo and host, on DuckDB and SQLite, natively on Windows and in WSL.
- [ ] A comparison of all tables (sorted rows) between stores built by `main` and by this branch is equal: full build of this repository (one-time check), and a seeded series of random edits, renames and deletions with incremental builds on both backends (one-time against `main`; a test compares incremental with full as the existing tests do).
- [ ] Tests for values with quotes, backslashes, `$1`, `?`, `--`, NUL, non-ASCII, very long text, a lone surrogate, None and floats, for each table with text columns.
- [ ] A test counts the statements of a full DuckDB build and fails if the count grows with the number of rows instead of the number of batches.
- [ ] `pytest tests/test_graph_tested_by.py tests/test_graph_feature_map.py tests/test_graph_feature_nodes.py --noconftest` and every other graph test that runs on a small repo pass in WSL.

## Files
- src/agentic_pipeline/repo_graph/store.py, tests/test_graph_batch_writes.py (new)

## Out of scope
Faster parsing, parallel builds, schema changes, CI configuration, and the Codex or MCP parts.

## Decisions
- Run the decision-citation gate and cite whatever it names; read the accepted decisions on the graph store first.
