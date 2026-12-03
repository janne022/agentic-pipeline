# Ticket 558-utf8-output: Decode git and gh output as UTF-8

issue: #558
branch: claude/558-utf8-output

## Goal
Commands that read `git` or `gh` output decode it as UTF-8 on Windows too (#558).

## Requirements
1. Reproduce first: show natively on Windows how `apipe labels apply` fails when `gh` prints UTF-8 text with a byte that cp1252 does not define. Put the confirmed cause in the PR body.
2. Every `subprocess` call in `src/agentic_pipeline/` that runs `git` or `gh` and reads text passes `encoding="utf-8"`. Do not add `errors=` where there is none: decoding stays strict, so Linux with a UTF-8 locale behaves the same. Keep `errors=` where it is set today.
3. Leave these files for later, and list them as named exceptions in the test of requirement 4: the guard modules (`guard_adapter.py`, `guard_plugin.py` and other guard code, which get a PR of their own), and `manifest.py` and `repo_graph/**`, which PR #555 is changing.
4. A test parses the source with `ast` and fails on a `git` or `gh` text call without an explicit encoding, outside the named exceptions. If the command is not a literal at the call, decide by reading the code and make the rule of the test simple and stated. An exception that is no longer needed also fails the test.
5. Vendored copies under `.apipe/pipeline/` are regenerated with the repo's own command where their source changed.

## Acceptance
- [ ] A test with a fake `gh` that prints such a byte fails before the change and passes after it, natively on Windows, for the `labels` helper.
- [ ] The `ast` test fails when one `encoding=` is removed (shown in the report), and passes on the head.
- [ ] The existing tests of every changed module pass in WSL.

## Files
- src/agentic_pipeline/*.py with such calls, vendored copies, tests/test_subprocess_encoding.py (new), tests/test_labels.py or its equivalent

## Out of scope
Calls that run other programs, file reads, the guard, and refactoring the calls into a shared helper. The PR says "Part of #558".

## Decisions
- Run the decision-citation gate and cite whatever it names.
