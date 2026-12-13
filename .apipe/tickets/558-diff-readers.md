# Ticket 558-diff-readers: Windows: diff readers decode UTF-8; encoding test sees every call

issue: #558
branch: claude/558-diff-readers

## Goal
The diff gates and the other readers of file contents through `git`/`gh` decode UTF-8 on every system, and the encoding test sees every call (#558, the part left after #559 and #560).

## Requirements
1. The calls that read file contents (`gate_entry._read_diff`, `diffsource._git`, the `gh api` contents call in `mergedecide.merge_exec`, `mergerepo._run`, and any other `git`/`gh` call that returns file contents or diffs) decode with `encoding="utf-8"` and an explicit error handler, so that a diff with `Í` (bytes `C3 8D`) is scanned on Windows (today: `AttributeError: 'NoneType' object has no attribute 'strip'` in `secrets` and `g0-laziness`) and a diff with a byte that is not UTF-8 is scanned on both systems instead of crashing. Choose the handler (`surrogateescape` keeps every byte distinct; `replace` loses non-UTF-8 bytes) and state why; a secret or a laziness marker written in ASCII must still be found next to such a byte (test). Where the output is written back (e.g. a patch applied), it must round-trip byte for byte.
2. `tests/test_subprocess_encoding.py`: the `merge_exec` exemption is narrowed to the one call that needs it (or removed), so its `gh pr merge` call is checked; the test sees `from subprocess import *` and `import subprocess as sp` aliases (or fails on a star import in `src/`); `manifest.py` and `repo_graph/**` lose their named exceptions (fix their calls).
3. The guard modules (`guard_plugin.py`, `guard_adapter.py`, `guard_hook.py`) are not changed here: they stay named exceptions with a reason pointing to a new issue (milestone v0.6.0) for their own PR.
4. On Linux with a UTF-8 locale nothing changes for UTF-8 text.

## Acceptance
- [ ] Failing first: a test with a branch diff holding `Í` runs `secrets` and `g0-laziness` through `gate_entry` natively on Windows and in WSL and finds an ASCII secret marker next to it; fails on `main` on Windows.
- [ ] A test with a non-UTF-8 byte (`\xff`) in the diff: scanned, not a crash, on both systems; the ASCII finding next to it is reported.
- [ ] `tests/test_subprocess_encoding.py` fails on a new call without encoding, on a star import or alias, and has no exception for `manifest.py`, `repo_graph/**` or the whole `merge_exec`.

## Files
- src/agentic_pipeline/gate_entry.py, diffsource.py, mergedecide.py, mergerepo.py, manifest.py, repo_graph/ (calls only), tests/test_subprocess_encoding.py, new tests

## Out of scope
The guard modules (their own PR), `runner.py` gate command output (state it in the new issue if it is not trivially the same fix).

## Decisions
- Run the decision-citation gate and cite whatever it names.
