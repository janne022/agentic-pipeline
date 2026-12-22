# Ticket scale-flake: Make the guard scaling test robust to CI load

issue: #680
branch: claude/scale-flake

## Goal
Stop `tests/test_guard_segments_equivalence.py::test_unbalanced_huge_token_scales_linearly` from failing at random under CI load (seen at ratio 65.85 against `SCALE_MAX_RATIO` 64 on PRs #700 and #693) without weakening what it proves: the guard's segment/quote scanners are linear, not quadratic.

## Requirements
1. Size 80_000 vs 5_000 gives an expected ratio of 16 for linear code and 256 for quadratic code. Make the measurement robust: for each scanner, measure the ratio up to 3 times and assert on the smallest ratio (a real quadratic scanner fails every attempt; a noisy linear one passes one). Apply the same to the other scaling tests in the file that use `SCALE_MAX_RATIO` for a "must be below" assertion; keep any "must be at or above" assertion (the self-check that a quadratic reference is detected, around line 212) meaningful — it must still fail on linear code.
2. Do not raise `SCALE_MAX_RATIO` above 100 and do not drop any scanner from the checked set.
3. Keep runtime of the file roughly the same in the passing case (retry only when an attempt fails).

## Acceptance
- [ ] `wsl_pytest tests/test_guard_segments_equivalence.py` passes.
- [ ] The quadratic self-check still passes (a quadratic reference is detected as above the ratio).
- [ ] `wsl_pytest tests/test_guard_segments_equivalence.py -n 8 --count 3` or a repeated run (run the file 3 times in one invocation with `-p no:randomly` via parametrize or a loop) passes; state what was run.

## Files
- tests/test_guard_segments_equivalence.py

## Out of scope
Changing the guard scanner code.

## Decisions
- Run the decision-citation gate and cite what it names.
