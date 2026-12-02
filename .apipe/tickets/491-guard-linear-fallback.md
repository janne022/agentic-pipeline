# Ticket 491-guard-linear-fallback: Guard: linear tokenizing on the fallback paths

issue: #491
branch: claude/491-guard-linear-fallback

## Goal
`_quotes_balance` and `_shell_tokens` in the guard still tokenize with `shlex.shlex`, which grows tokens one character at a time: quadratic on one huge quoted token. Make both linear with identical results.

## Requirements
1. Security-sensitive parsing: results must be identical to today's for every input, including when `ValueError` is raised (`_quotes_balance` returns False; `_shell_tokens` falls back to `value.split()`).
2. Both functions use shlex with `posix=True`, `whitespace_split=True`, no commenters and NO `punctuation_chars`. `_split_line` uses `punctuation_chars=_SHELL_PUNCTUATION`, so it is not a drop-in: `a;b` is one token here and three there. Either add a keyword such as `punctuation: bool = True` to `_split_line` (with its own word-run regexes), or write a small sibling that shares the quoted-span code. Do not change what existing `_split_line` callers get.
3. Check shlex's details without punctuation_chars: `escapes=False` sets `escape=""` and `escapedquotes=""`; an empty quoted word `''` yields an empty token; adjacent quoted and bare parts join; a trailing backslash raises `ValueError`; which characters count as whitespace.
4. Remove the `shlex` imports in those two functions. Leave `_line_tokens` and all rules alone.

## Acceptance
- [ ] `pytest tests/test_guard_segments_equivalence.py` passes, extended with both functions against the old shlex implementations (kept as a reference in the test) on the existing corpus plus a seeded random corpus over quotes, backslashes, spaces, tabs, newlines, CR, `;|&()<>#$` and letters, for `escapes` True and False.
- [ ] A scaling test (N vs 4N, best of 3, ratio below 8) covers the unbalanced-quote fallback path with one huge quoted token and fails on `origin/main`.
- [ ] `pytest tests/test_pipeline_guard.py tests/test_guard_segments_equivalence.py tests/test_guard_config_protection.py tests/test_guard_ge_heredoc.py tests/test_guard_adapter.py` passes.

## Files
- src/agentic_pipeline/guard_plugin.py (`_shell_tokens` ~587, `_split_line` ~1220, `_quotes_balance` ~1426)
- tests/test_guard_segments_equivalence.py

## Out of scope
Any change to guard rules, refusals or messages; `_line_tokens`.

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
