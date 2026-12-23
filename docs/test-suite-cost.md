---
doc_id: test-suite-cost
kind: reference
title: Test-suite cost measurements and the focused local test command
status: current
covers:
  - tests/conftest.py
  - tests/graph_fixture/test_graph_reference_scan_cost.py
  - tests/test_e2e_cleanup_paths.py
  - tests/test_merge_freshness.py
file_hashes:
  - 3dbb52d05464 tests/conftest.py
  - 4570ece747bc tests/graph_fixture/test_graph_reference_scan_cost.py
  - 642a2866d293 tests/test_e2e_cleanup_paths.py
  - 3b2ba35fc630 tests/test_merge_freshness.py
fingerprint: sha256:9e1281c26bc43c8509b3bfd6bc3cb6e972a634326f1d5bc4730e6a198a0ca67d
---

A consolidated record of the test-suite timing measurements taken for issue #128
(from PR #126, draft PR #141 and PR #176), what each does and does not show, what was
never measured, and the command to run only the tests for a changed surface.

# Test-suite cost measurements and the focused local test command

## What it does

It collects the numbers that exist, with their provenance, so nobody has to
reconstruct them from PR comments. It also names the gaps: anything not listed under
"Measured" below was not measured.

## Measured

All of these are single runs, not a controlled experiment. Dependencies and the
database image were warmed before timing in the hosted runs (see "Not measured").

| Run | Commit | Where | Python suite | Gherkin suite |
|---|---|---|---|---|
| Landed base (PR #141 run 41537614921) | `1be7c5ae97c2eb5fe9f7f2374ac6793a6e4444fa` | GitHub-hosted Linux | 1974 passed, 15 skipped, 1177.04 s | 29 scenarios, 127 steps, 28.989 s |
| PR #126 candidate (PR #141 run 41723488883) | `4304f5fa030ba416b493eb41ae1b28882d4e0d42` | GitHub-hosted Linux | 1979 passed, 15 skipped, 1045.50 s | 29 scenarios, 127 steps, 24.582 s |
| Before PR #176 | not recorded in the PR | self-hosted Linux runner | about 40 min, plus a duplicate unit job | not recorded |
| After PR #176 | not recorded in the PR | self-hosted Linux runner | 1976 passed, 15 skipped, about 25 min | not recorded |

Notes on reading the table:

- The first two rows have different test counts (1974 vs 1979) and different commits.
  The PR text says they "do not prove a causal speedup". Do not quote the 132 s
  difference as the effect of #126.
- The top-30 slowest tests of the landed-base run are in the artifact
  `issue-128-pytest-baseline` of run 41537614921. The slowest item there is the
  `graph_caps` fixture setup at 220.58 s. No conclusion about the fixture was
  recorded; this doc does not draw one.
- An earlier candidate run reported in PR #126 comments (1990 passed, 4 skipped,
  1313.21 s; Gherkin 29 scenarios in 64.465 s) was executed in the PR #126 candidate
  worktree. It is not a landed-base measurement. PR #126 itself states that a
  1990/4 run reported as 1358.47 s "was not established" as associated with the
  landed base.
- A five-run `project_graph` benchmark in a PR #126 comment (median 36.413 s on the
  pre-fix base, 19.702 s on the candidate, 250 contract rows in both) measured the
  `graph_view.py` change from that PR. That change was dropped when #126 was
  reconciled with #154 (main carries #154's `reference_paths` index instead), so the
  benchmark does not describe the code on `main`.
- PR #176 profiling (self-hosted runner): first index build 423 s; one
  whole-repository `project_graph` call 84 s, with about 60 tests making one;
  reading an existing store 0.2 s. #176 memoizes the projection in
  `tests/conftest.py`.
- Focused tests: 14 passed in about 0.4 s in the PR #126 review rounds; 16 passed in 0.67 s on current main (2026-11-15).

## Not measured

- **No cold-install run.** Every hosted run warmed dependencies and the database
  image before timing. No run measured a fresh checkout with an empty package
  cache, and none ran on the historical Hermes VM. A cold measurement was never taken
  on any runner, including the self-hosted WSL runner.
- No local (developer machine) full-suite timing is recorded.
- No before/after pair with the same test count, same commit parent and repeated
  runs. Run-to-run variance is unknown.
- No coverage measurement.
- No timing of the Gherkin suite before or after #176, and no top-30 durations for
  the post-#176 run.
- Cleanup-ownership evidence for non-compose test containers and for the external
  merge-on-done branch/worktree cleanup is not covered here.

## Using it: the focused local command

To run only the tests for the surfaces the #128 work touched, without paying for the
whole suite or the first graph index build:

```bash
uv run pytest -q tests/graph_fixture/test_graph_reference_scan_cost.py tests/test_e2e_cleanup_paths.py tests/test_merge_freshness.py
```

To see where time goes in any selection, add `--durations=30`:

```bash
uv run pytest -q --durations=30 tests/test_merge_freshness.py
```

The full suite is `uv run pytest -q`. `AGENTS.md` puts it at about 25 minutes on
Linux, of which the first graph index build is about 9 minutes. Linux CI is
authoritative; some tests need bash/WSL and fail on a plain Windows host.

Tests that project the real repository (the `tests/test_graph_*` modules) trigger the
index build on first use and are the expensive ones. For a change outside the graph
code, select by file or `-k` instead of running them.

## Known limitations

- The focused command above is a fixed list for the #128 surfaces. To select the
  test files a diff can reach, use `tools/affected_tests.py`, which CI runs on
  pull requests.
- #176 lists what it left slow: the 9-minute first index build and about ten
  tests that each project with a different `NODE_CAPS` (around 50 s each). CI
  now runs with `pytest-xdist` (`-n auto`); the measurements here predate it.

## Changing it

Add a measurement only with its commit SHA, runner, test counts and total time, and
say whether dependencies were warm. If a number comes from a different checkout than
the one it is attributed to, say so. Re-run the verification command below when the
focused file list changes.

## Verification

```bash
uv run pytest -q tests/graph_fixture/test_graph_reference_scan_cost.py tests/test_e2e_cleanup_paths.py tests/test_merge_freshness.py
```

Result: 16 passed in 0.67s on Linux (WSL), 2026-11-15, at origin/main 2f3ba14e6b.

## Change log

| Date | Change |
|------|--------|
| 2026-11-15 | Initial version. |
