# Ticket 558-file-bytes: Gates give a result for text in another encoding

issue: #558
branch: claude/558-file-bytes

## Goal
The diff gates and the gate runner give a result for text that is not valid in the expected encoding, on Windows and Linux (the rest of #558, apart from the guard).

Today: on Windows, `secrets` and `g0-laziness` end in `AttributeError: 'NoneType' object has no attribute 'strip'` when the branch diff has a UTF-8 file with `Í` (bytes C3 8D). On Linux they end in `UnicodeDecodeError` when the diff has a cp1252 file. `runner.py` fails the same way when a gate command prints such a byte.

## Requirements
1. Diff text (`gate_entry._read_diff`, the diff caller of `diffsource._git`) is decoded as UTF-8 with `errors="replace"`. Every ASCII character stays, so a finding on a line with an undecodable byte is still found, with the right file and line number. Line splitting must not change: check `\r`, `\x0b`, `\x0c`, `\x85` and U+2028, which `str.splitlines` treats as line ends, and universal newlines in text mode. If this exposes a way to hide a line from a gate that `main` does not have, stop and report it.
2. `diffsource._git` and `mergerepo._run` serve several callers. Split them or give them a parameter, so that refs and paths stay strict UTF-8 and only file text is replaced.
3. The `gh api .../contents/` call in `mergedecide.merge_exec` uses only the return code. Do not decode its output at all.
4. `runner.py`: the output of gate, contract-drift, e2e and docker commands is decoded so that it never raises. Output that is valid UTF-8 is shown as UTF-8. Other output on Windows is decoded with the code page that is used today, with `errors="replace"`; on Linux as UTF-8 with `errors="replace"`. The result (PASS or FAIL) depends only on the exit code, as today.
5. The gate reports (text and JSON) can be printed when they contain U+FFFD or non-ASCII text, also on a Windows console with cp1252.
6. Update `tests/test_subprocess_encoding.py`: remove the entries that are no longer needed, cover `from subprocess import *`, and check `gh pr merge` in `merge_exec`.
7. Regenerate the vendored copies with the repo's own command.

## Acceptance
- [ ] Tests, failing first, natively on Windows and on Linux: a branch diff with a cp1252 file, one with a UTF-8 file with `Í`, and one with both gives a gate result. A planted finding (built at run time from harmless parts) on the same line as the undecodable byte, and one after it, are found with the right line number.
- [ ] Test: for a diff that is valid UTF-8, the gates' findings and receipt are the same as on `main`.
- [ ] Tests for requirement 4: exit code 0 and 3, byte 0xE5, UTF-8 `Í`, and both.
- [ ] The tests of every changed module pass in WSL.

## Files
- src/agentic_pipeline/gate_entry.py, diffsource.py, mergedecide.py, mergerepo.py, runner.py, vendored copies, tests

## Out of scope
The guard modules, `manifest.py`, `repo_graph/**`, and what the gates look for. The PR says "Part of #558".

## Decisions
- Run the decision-citation gate and cite whatever it names.
