---
doc_id: handoff
kind: feature
title: "apipe handoff"
status: current
covers:
  - src/agentic_pipeline/handoff.py
file_hashes:
  - d5e4a37a2406 src/agentic_pipeline/handoff.py
fingerprint: sha256:a3a3fc04f173a2e43e279f72bdb05a337cd24f2d762b17ce7cf260461fd08c7b
---

# apipe handoff

See also: `docs/tickets.md` (durable task tickets for subagent handover).

`apipe handoff [--repo .] [--base main] [--max-bytes N] [--json] [--out FILE]`
prints a short Markdown brief for the next session.

## What is read

- Open PRs and open issues: `gh pr list` and `gh issue list` (50 each). If `gh`
  is missing or fails, the failure is listed under Errors and the exit code is 0.
- Git worktrees: `worktrees.collect` with no fetch and no `gh`.
- Guard refusals: `.apipe/runs/*.jsonl` lines that carry a string `rule_id`,
  grouped by rule with up to three top `shape` values (120 characters each), the
  argument-free form of the refused command that the guard writes (see
  `docs/activity-ledger.md`). A line without one shows as `?`.

## What is never read or copied

Any other ledger field (for example `command`, `path`, `tool`) is ignored.
Nothing is fetched or written in the repo; the only network use is the two
`gh ... list` calls. `--out` writes the brief to the file you name.

## Cap

Output is at most `--max-bytes` UTF-8 bytes (default 8000, minimum 200). Items
are dropped from the end of the longest sections with a
`... truncated (N more)` line; as a last resort the text is cut at a character
boundary. Exit code 2 means `--repo` is not a git repository.
