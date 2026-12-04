# Ticket diff-binary-marked: Diff gates read text files that git marks as binary

issue: none
branch: claude/diff-binary-marked

## Goal
The diff gates see the text of every changed text file, also when git would show it as binary. `gate_entry._read_diff` and `diffsource._run_diff` run `git diff --unified=0 <spec>`. A `-diff` or `binary` attribute in the `.gitattributes` of the checked-out branch, or a NUL byte in the file, makes git print "Binary files ... differ". Then `secrets`, `g0-laziness` and `db-guard` see no added line of that file.

## Requirements
1. One shared function gets the diff of a range for both readers. It first runs the same `git diff --unified=0 <spec>`. Then it finds the files that git showed as binary (for example with `git diff --numstat -z`, which prints `-` for both counts) and decides for each whether it is text to scan:
   a. the new version has no NUL byte in the first 8000 bytes (git's own test): scan it;
   b. the file has an extension the gates have rules for (`g0.EXTENSION_LANG`, `.sql`, and text formats where secrets are usual: choose a short, explicit list): scan it even with a NUL;
   c. anything else (images, archives, fonts): stays binary, as today.
   Deleted files need no text.
2. The files to scan are read again with `git diff --text --unified=0 <spec> -- <paths>` and their text replaces their "Binary files" entry, so that each file occurs once and the order is fixed. Paths go to git literally (`--literal-pathspecs`), NUL-separated where git allows it, without exceeding command line limits on Windows. A renamed file that is binary-marked keeps its rename header.
3. A NUL in the text does not hide the rest of the line or the file: check that the rules work on a line that holds NUL, and treat it in the safe direction.
4. User and repo configuration cannot change the text the gates read: pass `--no-ext-diff`, `--no-textconv`, `--no-color`, and fixed prefixes (`--src-prefix=a/ --dst-prefix=b/`), if each is supported by the oldest git the project supports. `.gitattributes` with a custom `diff=<driver>` gives the same added lines. `core.quotepath` stays as it is (handled in another ticket).
5. If a later git command fails, the gate ends with the same error and exit code as when the first one fails. Never scan a partial diff as if it were whole.
6. The gate output has one note that names the files read as text although git marks them as binary (bounded in number), so that the owner sees them. Receipts keep their fields and the state rules (`SCANNED`, `EMPTY`).
7. A diff without binary-marked files is byte-identical to today's, and costs at most one more git command.
8. Look for other readers with the same gap (`protected_set.py`, `dev_mcp.py`, `test_correction.py`, the guard's push check, `runner.py`) and state for each what was decided. Change those that decide whether something passes.
9. Vendored copies are regenerated with the repo's own command, and the vendored gates work without the installed package.

## Acceptance
- [ ] Failing first, through both readers and the vendored `run_gate.py` on a real git range: a secret, a laziness finding and a db-guard finding in a file marked `binary`, marked `-diff`, marked `diff=<driver>` with a textconv, and in a `.js` file with a NUL in a comment, are reported with the right file and line number.
- [ ] Tests: a PNG stays unread and gives no finding; a deleted, renamed and mode-changed binary-marked file; a path with a space, non-ASCII, a glob character and a leading `-`; many files (over the Windows command line limit); a failing second git command; a `.gitattributes` changed in the same diff.
- [ ] A test that a diff without such files is the same as `git diff --unified=0`.
- [ ] The outputs of the gates for the last 10 merge commits on `main` are the same before and after (one-time check, reported in the PR; explain each difference).
- [ ] `tests/test_file_bytes_matrix_558.py`, `tests/test_diff_line_ends.py` and the tests of every changed module pass in WSL, and the new tests natively on Windows. If a test pins today's behaviour for NUL or UTF-16, change it only as far as requirement 1 demands and say so.

## Files
- src/agentic_pipeline/gate_entry.py, diffsource.py, the module with the shared function, vendored copies, tests/test_diff_binary_marked.py (new)

## Out of scope
Decoding UTF-16, quoted paths in headers, new rules, the manifest's `gates:`.

## Decisions
- Run the decision-citation gate and cite whatever it names.
