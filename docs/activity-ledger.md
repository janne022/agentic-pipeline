---
doc_id: activity-ledger
kind: feature
title: Activity ledger and delegation report
status: current
covers:
  - src/agentic_pipeline/activity_ledger.py
  - tests/test_activity_ledger.py
  - src/agentic_pipeline/usage_report.py
  - tests/test_report_usage.py
  - src/agentic_pipeline/feature_surfaces.py
file_hashes:
  - 98f4d86fc3c7 src/agentic_pipeline/activity_ledger.py
  - 325311c1509d src/agentic_pipeline/feature_surfaces.py
  - 034f7827e1ac src/agentic_pipeline/usage_report.py
  - 4027016d1bb8 tests/test_activity_ledger.py
  - 573eb13ab005 tests/test_report_usage.py
fingerprint: sha256:d535ce83ed516e6c98a2f2f4774ef9c742da7581be7fbde79fccdc31833b0e78
---

Records which agent (main session or a named subagent) made each tool call in a Claude Code session, and reports it per session.

# Activity ledger and delegation report

`apipe analytics` reads these files next to the controller database and the review
findings: [analytics](analytics.md).

## What it does

A hook payload is reduced to one JSON line in `.apipe/runs/<session_id>.jsonl`:
`ts`, `event`, `actor`, `agent_id`, `tool`, `path` (only for Write, Edit,
MultiEdit, NotebookEdit), and for Agent/Task calls `spawn` (the
`subagent_type`, or `general-purpose`) and `model`. `actor` is the
`agent_type` when the payload has one (also a main session started as an agent,
for example `planner`), else `subagent` when `agent_id` is set, else `main`.

Never recorded: command text, prompts, file contents, tool output. The
directory carries its own `.gitignore` (`*`).

## Why it exists

"I cannot tell which agent I am using and then it just does everything"
(#311). The delegation split there needed a hand-written transcript miner.

## Using it

```bash
echo '{"hook_event_name":"Stop","session_id":"s1","cwd":"."}' | python -m agentic_pipeline.activity_ledger
uv run apipe report delegation [--repo PATH] [--session ID | --all]
```

The report prints one row per actor: calls, writes, calls by tool, spawns. On
a `Stop` event the hook prints `{"systemMessage": "this turn: main 0 edits ·
frontend-worker 14 edits · spawned: qa-judge×1"}`, counted since the previous
Stop (streamed, keeping at most the last 5,000 lines in memory).

## Shell search and polling (`misuse` field)

A `Bash`/`PowerShell` ledger line may carry `"misuse": [...]`, a sorted list of
category names found in the executed command segments (text in quotes,
heredocs, comments and command substitutions does not count): `shell-search`
(`grep`, `rg`, `find`, `cat`, `head`, `tail`, `sed -n`, `Select-String`,
`Get-Content`) and `poll` (`sleep`, `Start-Sleep`, or a `while`/`until` loop
that sleeps). The command word is read through the wrappers `timeout`, `env`,
`xargs`, `nohup`, `time` and `command`, as in guard rule G-P; `bash -c`, `$(...)`
and scripts are not followed. Only the names are stored, never the command. Calls with no
category carry no field; old ledger files are not back-filled.

```bash
uv run apipe report tools [--repo PATH] [--session ID | --all]
```

Prints `session  bash-calls  shell-search  poll`, one row per session file
(sorted by mtime; default: the most recent). An unknown session exits 2; with no
Bash entries it prints `no tool-misuse data recorded`.

## Pipeline tool calls (`apipe` field) and `apipe report usage`

A `Bash`/`PowerShell` line may carry `"apipe": [...]`, a sorted list of the
`apipe` command names run in the command, for example `["labels apply",
"ticket brief"]`. It reads `apipe ...` and `uv run [options] apipe ...`, through
the wrappers above. (`python -m agentic_pipeline.cli` is not a working entry
point, so it is not read.) A name is always one from the static tuple
`APIPE_COMMAND_NAMES` (`feature_surfaces.cli_call_ids()`: the CLI ids cut to two
words, plus the subcommands of the hand-dispatched `ticket`, `labels`, `ext` and
`flow`; a test fails until a new subcommand is added), or `?` for anything else:
an argument is never stored, and nothing after a known name is read. A bare
`apipe ticket`, or one with an unknown second word, records `ticket`, never the
word. `controller` stays one name (its operations are one subsystem), and so
does any dispatcher that is a single leaf. `apipe` has no top-level option except
`-h`, so `apipe --repo x ticket brief` is an argparse error and records `?`. The
hook does not import `agentic_pipeline.cli`. MCP tools need no field: `tool`
already holds `mcp__apipe__<tool>` and `mcp__apipe-dev__<tool>`.

MCP calls reach the ledger only if the ledger hook's `PostToolUse` matcher
includes `mcp__*` tools (for example `mcp__apipe.*`, or no matcher). The
installer registers no ledger hook yet (#464), so there is no matcher to check
here; a matcher such as `Bash|PowerShell` would list every MCP tool as never
called, and the report says so in its note.

```bash
uv run apipe report usage [--since YYYY-MM-DD] [--repo PATH] [--json]
```

Reads every ledger file under `.apipe/runs` and prints calls per pipeline tool
(`cli:<name>`, `mcp:<tool>`, `mcp-dev:<tool>`) and role (`actor`), with a total,
then every CLI command and MCP tool with zero calls in the window. A bare
dispatcher (`cli:ticket`, `cli:labels`, `cli:flow`, `cli:ext`: any id that is the
first word of a longer id in `feature_surfaces.cli_call_ids()`) is never listed
as zero-call, because its subcommands are the real tools; a call recorded as the
bare dispatcher still appears in the calls table. Only
`PostToolUse` lines are calls; `guard_refusal` lines and `PreToolUse` lines are
not, and failed calls (`PostToolUseFailure`) are not counted either, so a tool
that only ever failed appears as never called. `--since` compares UTC dates and includes that day; a malformed date exits
2. It states the number of sessions, the first and last timestamp, and that calls
recorded before the field existed carry no subcommand names. With no data it
says so and prints no zero-call list; with only guard refusals it says the
activity hook seems not to be registered.

## Guard refusals (`guard_refusal` lines)

Every refusal returned by `python -m agentic_pipeline.guard_hook` appends
`{"ts","event":"guard_refusal","actor","agent_id","tool","rule_id","shape"}`.
`rule_id` is the leading `[G-...]` id, or `fence-W`, `fence-S`, `push-gates`,
`internal`, `other`. `shape` is the command words only (for example
`Bash: cd ; git status`): never arguments, paths, URLs or values; at most 4
segments and 200 characters. Write failures are swallowed and never change the
guard's verdict. `apipe report delegation` ignores these lines.

```bash
uv run apipe report guard [--repo PATH] [--session ID]
```

Prints one line per rule (`<rule_id>  <count>`, most refused first) followed by
up to five indented `<count>  <shape>` lines. Default: all sessions combined.
No ledger files exits 2; a ledger without refusals prints `no guard refusals
recorded`.

Every repo running `python -m agentic_pipeline.guard_hook` records refusals.
That includes this repo, which runs the installed guard in checkout mode (the
old `.claude/hooks/pipeline_guard.py` dev hook is gone).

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
