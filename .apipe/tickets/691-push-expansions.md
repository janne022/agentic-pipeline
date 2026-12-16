# Ticket 691-push-expansions: Guard refuses brace and other expansions in push refspecs

issue: #691
branch: claude/691-push-expansions

## Goal
The guard refuses the remaining shell expansions that can turn a push refspec or remote into a protected ref: bash brace expansion and PowerShell `@(...)`, with a stated choice for globs and `~` (#691, follow-up of #690/#591).

This branch starts from `claude/591-push-substitution` (PR #690, not merged yet): extend `_NON_LITERAL_WORD_RE` / the push-positional check in `src/agentic_pipeline/guard_plugin.py` that #690 added.

## Requirements
1. Refuse an unquoted `{...,...}` brace expansion (and `{a..b}` sequences) and `@(` in a push's remote/refspec words, with the same "write the refspec literally" message.
2. Globs (`*`, `?`, `[...]`) and a leading `~` in push remote/refspec words: refuse them unless that refuses an ordinary literal refspec used in the repo (search docs, skills, role files, AGENTS.md); state the choice and the reason in the PR body.
3. Remove the now-unreachable variable-refspec branch of `guard_adapter._push_gate_failures` (`guard_adapter.py` ~1819-1823) and its `_has_variable_refspec`/`variable_refspec` plumbing if nothing else uses it; otherwise keep it with a comment saying it is defence in depth.
4. Threat model and accepted gaps stated in the PR body and the plugin docstring.

## Acceptance
- [ ] Rows in `tests/test_guard_push_refs.py` for `{main,x}`, `{a..b}`, `@(Get-X)`, and the chosen glob/`~` behaviour; they fail on main (and on #690's head) and pass here.
- [ ] Differential of `_check_default_branch_push` against #690's head over the guard/push test string corpora: every difference is one of these forms (count and samples in the PR body).
- [ ] `-k "guard or push"` passes in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/guard_plugin.py
- src/agentic_pipeline/guard_adapter.py (dead branch only)
- tests/test_guard_push_refs.py
- docs/install-claude.md

## Out of scope
UTF-8 decoding (#613). Aliases/push.default.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
