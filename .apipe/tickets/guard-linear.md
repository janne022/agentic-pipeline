# Ticket guard-linear: guard: make _command_segments linear on long quoted arguments

issue: none
branch: claude/guard-linear-segments

## Goal
`guard_plugin._command_segments` (src/agentic_pipeline/guard_plugin.py ~1170) is about O(n^2) on a command with a long multi-line quoted argument (e.g. `git commit -m "<20k lines>" && git status`). Measured best-of-3: 5000 lines 0.036 s, 10000 0.113 s, 20000 0.447 s, 40000 1.82 s (x4 per doubling). `tests/test_pipeline_guard.py::TestQuotedNewlines::test_long_multiline_quote_is_linear` (wall-clock `< 2` s at 20000 lines) failed CI on main a396f7e846 at 2.13 s. Every guarded shell call pays this cost, and the guard refuses commands only above 256 KiB. Make it linear without changing any parse result.

## Requirements
- Profile first (cProfile or timing of each stage: `_shorten_long_words`, `_strip_heredoc_bodies`, `_logical_lines`, the shlex loop, the segment loop) on the 20000- and 40000-line inputs and name the quadratic stage in the report. Do not commit the profiling script.
- Fix only that stage so the whole call is linear. If the cause is `shlex.shlex` growing one huge token by string concatenation, replace the per-line shlex tokenisation with a tokeniser that produces byte-identical tokens for every input (same `posix=True`, `whitespace_split=True`, `punctuation_chars=_SHELL_PUNCTUATION`, `commenters=""`, and the `escapes=False` settings `escape=""`, `escapedquotes=""`), or otherwise avoid the quadratic path while keeping the shlex semantics. Keep raising ValueError where shlex would (unbalanced quotes), so the `strict` and fallback paths behave the same.
- Security invariant (this is guard parsing): for every input, `_command_segments(cmd, escapes, strict)` returns exactly what it returns on main, or raises exactly when main raises. Prove it with an equivalence test: compare against a reference that runs the original shlex path (keep a private `_command_segments_reference` in the test module, or call `shlex` directly in the test) over every command string used in `tests/test_pipeline_guard.py`, `tests/test_guard_*.py` and `tests/test_claude_code_setup.py` parametrizations you can collect, plus generated cases (quotes, escapes, `$'...'`, comments, heredocs, punctuation `;&|()<>`, CRLF, unbalanced quotes) for both `escapes=True` and `escapes=False`. State in the report the threat model: token boundaries and quote/escape handling unchanged, so no rule (G-A push, G-B3 escape, G-C, G-E) sees different words.
- Replace the wall-clock assertion in `test_long_multiline_quote_is_linear` with a load-insensitive scaling check: best-of-3 `time.perf_counter` of N=5000 and 4N=20000 lines; assert ratio < 8 (linear ~4, quadratic ~16) and the 4N run < 20 s; keep `len(command) > 150_000` for the large input and `segments[-1] == ["git", "status"]`.
- No other behaviour change. Files: `src/agentic_pipeline/guard_plugin.py`, `tests/test_pipeline_guard.py` (and a new test file for the equivalence test if cleaner). If `plugins/pipeline-guard/__init__.py` re-exports from the package, no change there.

## Acceptance
- [ ] Report names the quadratic stage with numbers before/after (20000 and 40000 lines).
- [ ] wsl_pytest `tests/test_pipeline_guard.py -k linear` passes 5 runs in a row.
- [ ] wsl_pytest equivalence test passes for both `escapes` values over all collected and generated cases.
- [ ] wsl_pytest `tests/test_pipeline_guard.py tests/test_guard_adapter.py tests/test_guard_config_protection.py tests/test_guard_ge_heredoc.py tests/test_claude_code_setup.py` passes.
- [ ] run_gates (base main) passes except the known supply-chain uv.lock WARN.

## Files
src/agentic_pipeline/guard_plugin.py, tests/test_pipeline_guard.py, tests/test_guard_segments_equivalence.py (new, optional)

## Out of scope
- Other parser rewrites or rule changes; pushing or opening the PR.
