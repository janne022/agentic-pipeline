# hpipe handoff

See also: `docs/tickets.md` (durable task tickets for subagent handover).

`hpipe handoff [--repo .] [--base main] [--max-bytes N] [--json] [--out FILE]`
prints a short Markdown brief for the next session.

## What is read

- Open PRs and open issues: `gh pr list` and `gh issue list` (50 each). If `gh`
  is missing or fails, the failure is listed under Errors and the exit code is 0.
- Git worktrees: `worktrees.collect` with no fetch and no `gh`.
- Guard refusals: `.hermes/runs/*.jsonl` lines that carry a string `rule_id`,
  grouped by rule with up to three top `command_shape` values (120 characters each).

## What is never read or copied

Any other ledger field (for example `command`, `path`, `tool`) is ignored.
Nothing is fetched or written in the repo; the only network use is the two
`gh ... list` calls. `--out` writes the brief to the file you name.

## Cap

Output is at most `--max-bytes` UTF-8 bytes (default 8000, minimum 200). Items
are dropped from the end of the longest sections with a
`... truncated (N more)` line; as a last resort the text is cut at a character
boundary. Exit code 2 means `--repo` is not a git repository.
