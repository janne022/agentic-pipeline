---
doc_id: activity-ledger
kind: feature
title: Activity ledger and delegation report
status: current
covers:
  - src/hermes_pipeline/activity_ledger.py
  - tests/test_activity_ledger.py
fingerprint: sha256:fd5d95a3b5b4b5836a4de70e32242417826573476ab3222d818e5161fe9a290a
---

Records which agent (main session or a named subagent) made each tool call in a Claude Code session, and reports it per session.

# Activity ledger and delegation report

## What it does

A hook payload is reduced to one JSON line in `.hermes/runs/<session_id>.jsonl`:
`ts`, `event`, `actor`, `agent_id`, `tool`, `path` (only for Write, Edit,
MultiEdit, NotebookEdit), and for Agent/Task calls `spawn` (the
`subagent_type`, or `general-purpose`) and `model`. `actor` is the
`agent_type` when `agent_id` is set, else `main`.

Never recorded: command text, prompts, file contents, tool output. The
directory carries its own `.gitignore` (`*`).

## Why it exists

"I cannot tell which agent I am using and then it just does everything"
(#311). The delegation split there needed a hand-written transcript miner.

## Using it

```bash
echo '{"hook_event_name":"Stop","session_id":"s1","cwd":"."}' | python -m hermes_pipeline.activity_ledger
uv run hpipe report delegation [--repo PATH] [--session ID | --all]
```

The report prints one row per actor: calls, writes, calls by tool, spawns. On
a `Stop` event the hook prints `{"systemMessage": "this turn: main 0 edits ·
frontend-worker 14 edits · spawned: qa-judge×1"}`, counted since the previous
Stop (streamed, keeping at most the last 5,000 lines in memory).

## Behaviour worth knowing

The hook always exits 0; failures print one line to stderr. A missing git
repo, an invalid session id (not `[A-Za-z0-9_-]`) or an unwritable root
records nothing. Each line is a single append, so concurrent hooks do not interleave.

## Known limitations

Installing the hooks into `.claude/settings.json` is not done here; it is a
follow-up under #314. Until then nothing calls the entry point.

## Changing it

Keep the recorded field set closed; `test_bash_command_text_never_stored`
pins it. Update this doc when the fields change.

## Verification

`uv run pytest tests/test_activity_ledger.py -q`
