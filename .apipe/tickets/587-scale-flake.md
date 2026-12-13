# Ticket 587-scale-flake: Guard: scaling tests robust under load

issue: #587
branch: claude/587-scale-flake

## Goal
The scaling tests of the guard tokenizers catch quadratic behaviour without failing from load on the runners (#587).

## Requirements
1. `test_fallback_tokenizers_scale_linearly` in `tests/test_guard_segments_equivalence.py` still fails for a quadratic tokenizer and does not fail from load: for example a larger size step (8x or 16x) so linear and quadratic ratios are far apart, more repetitions, or a quadratic reference measured in the same run. State the chosen bound and why in a comment.
2. The other ratio tests of the guard (`scaling_ratios_unbalanced` and its callers, and any other `perf_counter` ratio test under `tests/test_guard_*.py`) get the same treatment where their margin is as thin.
3. Each test stays under a few seconds.

## Acceptance
- [ ] A test with a deliberately quadratic tokenizer shows that the check still fails it.
- [ ] The changed tests pass 50 times in a row in WSL (`wsl_pytest` with `--count` is not available; loop with a parametrized repeat or run the file several times) and the measured ratios are in the PR body.

## Files
- tests/test_guard_segments_equivalence.py, other tests/test_guard_*.py with ratio tests

## Out of scope
The tokenizers themselves; `src/` is not changed.

## Decisions
- Run the decision-citation gate and cite whatever it names.
