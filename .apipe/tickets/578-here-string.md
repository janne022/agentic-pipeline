# Ticket 578-here-string: Guard: check the lines after a here-string or a trailing backquote

issue: #578
branch: claude/578-here-string

## Goal
The guard sees every line of a command that follows a here-string (`<<<`) or a line that ends with a backquote. Today it can drop or join those lines, so its rules do not check them.

## Requirements
1. `_strip_heredoc_bodies` in `guard_plugin.py` does not read `<<<` as the start of a heredoc (today it matches the last two `<`). A real heredoc on the same line, before or after a here-string, still works, and so do `<<-`, quoted and escaped delimiters, several heredocs on one line and `<<` inside arithmetic or quotes as far as it does today.
2. `_join_continuations`: a backquote at the end of a line is joined only where that cannot hide a command. In the Bash tool it closes or opens a substitution; in PowerShell it continues the line. If the function does not know the tool, the rules must see the text in both readings, or in the one that hides nothing. State the choice.
3. Find every other place that looks for `<<` or a trailing backquote (Grep in `guard_plugin.py`, `guard_adapter.py`, `plugins/pipeline-guard/**`, and vendored or generated copies) and treat it in the same way, or say why not. Copies stay equal.
4. Every rule that uses these functions gets a test on the rule's level: push to a default branch, push without a refspec, git outside the workspace, destructive database command, writes to the files that configure the guard, executed text. Each with the forbidden command on the line after a here-string and after a line that ends with a backquote.
5. No new refusal for ordinary commands: here-strings with harmless text, commit messages from a heredoc, PowerShell commands with continuations, Markdown with backquotes at the end of a line in a heredoc body or a quoted argument. Text that is only data stays data, as today.

## Acceptance
- [ ] Failing first: for each rule of requirement 4, the rows that `main` lets through are blocked; the PR lists which ones those were.
- [ ] A table of ordinary commands that pass on `main` and still pass.
- [ ] The equivalence tests of the segments and all guard tests pass in WSL, and the new tests on native Windows.
- [ ] A random comparison of `_strip_heredoc_bodies` before and after for commands without `<<<` and without a trailing backquote: no difference.

## Files
- src/agentic_pipeline/guard_plugin.py, its copies if there are any, the tests of the guard, docs/install-claude.md only if a statement in it changes

## Out of scope
The walker of the push directory in `guard_adapter.py` (PR #577 works on it), new rules, a general shell parser, files that configure the guard.

## Decisions
- Run the decision-citation gate and cite whatever it names.
