# Ticket diff-quoted-paths: Diff gates decode quoted paths

issue: none
branch: claude/diff-quoted-paths

## Goal
A file whose path git writes in quotes (non-ASCII letters with the default `core.quotepath`, `"`, `\`, tab and other control characters) is treated like any other file. Today `g0.diff_header_paths` returns None for it, and `parse_diff` falls back to a label that ends in `"`. So the file has no language, and the language rules of `g0-laziness` skip it. `protected_set` and `contractorphans` do not recognise such paths either.

## Requirements
1. One function in `g0.py` decodes git's C-style quoted path: `\a \b \t \n \v \f \r \" \\` and three-digit octal bytes, joined and decoded as UTF-8. Bytes that are not valid UTF-8 are handled as `decode_diff` handles them, and the result never raises. A malformed quoted path gives None.
2. `diff_header_paths` uses it for `---`, `+++`, `rename|copy from|to` and for the `diff --git` line of binary or mode-only files. There each side may be quoted or not on its own. An ambiguous line still gives None.
3. `parse_diff` labels the file with the decoded path, so language, test-file and suffix rules apply. When the path is None, the fallback label does not lose the suffix (no closing quote at the end).
4. `protected_set._parse`, `contractorphans._touched_files` and `dev_mcp.parse_hunk_headers` use the same header parser instead of splitting the `diff --git` line. A path with ` b/` or a space inside is then right as well. Their results for plain paths stay the same.
5. `vendored:` directories: a quoted path is now known, so a file under a vendored directory is skipped like its neighbours, and one outside is scanned. A path with `..`, an empty part or an absolute path is never treated as vendored. State this change in the PR.
6. Findings print the path so that control characters cannot reach the terminal or forge a line of output, including a newline in a file name. Plain and non-ASCII paths print as they are. Check the JSON reports, notes and receipts as well.
7. Other places that compare paths from `parse_diff` with paths from elsewhere (`runner.py:289` touched files, `diffsource`, `supply-chain`, `decision-citation`) give the right result for such a path. The PR lists each place and what was decided.
8. Diffs without quoted paths give exactly the same findings, notes and receipts as before. Vendored copies are regenerated with the repo's own command.

## Acceptance
- [ ] Failing first, on a real git range with the default `core.quotepath`: a laziness finding in `å.py`, in `mapp é/x.ts` and in a renamed non-ASCII file is reported with the right path and line.
- [ ] Unit tests for the decoder: each escape, octal sequences, invalid UTF-8, a truncated escape, a missing end quote, and a round trip against `git diff` for names that the file system allows (control characters, `"` and `\` on Linux only).
- [ ] Tests for requirement 4 (a protected test file with a non-ASCII name that loses an assertion is reported), 5 and 6.
- [ ] A seeded comparison with the sources of `main` on diffs without quoted paths: identical (one-time, reported in the PR).
- [ ] The tests of every changed module, `tests/test_diff_header_blindspot.py`, `tests/test_vendored_trees.py` and `tests/test_diff_line_ends.py` pass in WSL, and the new tests natively on Windows.

## Files
- src/agentic_pipeline/g0.py, protected_set.py, contractorphans.py, dev_mcp.py, vendored copies, tests/test_diff_quoted_paths.py (new)

## Out of scope
How the diff is read from git (`gate_entry._read_diff`, `diffsource._run_diff`: another ticket is changing them now), new rules, the manifest's `gates:`.

## Decisions
- Run the decision-citation gate and cite whatever it names.
