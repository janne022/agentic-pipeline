# Ticket diff-line-ends: Diff gates read whole lines

issue: none
branch: claude/diff-line-ends

## Goal
Every character of an added line reaches the diff gates. Today `g0.parse_diff` splits the diff with `str.splitlines()`, and the diff is read with universal newlines. So a lone CR, VT, FF, FS, GS, RS, NEL, U+2028 or U+2029 inside an added line ends it: the rest has no leading `+`, is taken as context, and no gate scans it. Later line numbers are also wrong.

## Requirements
1. A diff line ends only at LF, as git writes it. One shared helper in `g0.py` splits diff text that way, and `parse_diff` and every other parser of diff text use it: search for `splitlines` and line iteration on diff text in `src/agentic_pipeline/` (for example `_header_block` and the chunk loops in `g0.py`, `protected_set.py`, `contractorphans.py`, `dev_mcp.py`, the supply-chain and decision-citation gates, and `catalog`). Leave `splitlines` on other text alone. The PR lists each place and what was decided.
2. The diff is read without universal newlines (`gate_entry._read_diff`, `diffsource`, and every other reader of diff text, including a diff given as a file or on stdin), so that a lone CR stays in the line. CRLF files give the same findings and line numbers as today.
3. The rules see the whole line. Check each rule that works on an added line for code that stops at such a character: `$`, `^` with MULTILINE, `.`, `splitlines`, `strip`, comment detection, and the pairing of removed and added lines. Python and JavaScript treat some of these characters as line ends in source code, so text after one can be live code even if the text before it is a comment. A finding in either part must be reported.
4. An allow marker excuses what it excuses today on a normal line. Text before or after such a character must not become excused by a marker that did not excuse it on `main`. If git's line and the language's line differ, choose the stricter result and state it.
5. File headers: a path or content with such a character cannot start a fake `diff --git`, `+++` or `@@` line, and cannot hide a file. Check quoted paths (`core.quotepath`).
6. Diffs without these characters give exactly the same findings, notes and receipts as before.
7. Vendored copies are regenerated with the repo's own command.

## Acceptance
- [ ] Tests, failing first, for each of the nine characters, for `secrets`, `g0-laziness` and `db-guard` through the real readers: a finding after the character, before it, and on the next line is reported with the right line number.
- [ ] Tests for CRLF files, for a file with lone CR line ends (classic Mac), and for requirement 5.
- [ ] A seeded random test: inserting one of the characters, or replacing a space by one, never removes a finding from the diff.
- [ ] The outputs for the last 10 merge commits on `main` are the same before and after (one-time check, reported in the PR).
- [ ] The tests of every changed module pass in WSL, and the new tests natively on Windows.

## Files
- src/agentic_pipeline/g0.py and the parsers and readers of requirement 1 and 2, vendored copies, tests/test_diff_line_ends.py (new)

## Out of scope
New rules, the guard modules' own parsing of commands, and the manifest's `gates:`.

## Decisions
- Run the decision-citation gate and cite whatever it names.
