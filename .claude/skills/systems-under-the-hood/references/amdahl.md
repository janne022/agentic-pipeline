# Amdahl's law: decide before you optimize

Source: Bryant & O'Hallaron, *CS:APP* 2nd ed., Ch. 5.14.3 (and 5.14.1-5.14.2 for the
profile-first method). The book's own words: "to significantly speed up the entire system,
we must improve the speed of a very large fraction of the overall system."

## The law

A system takes `T_old`. A fraction `alpha` of that time is in the part you can improve, and
you speed that part up by a factor `k`. Then

    T_new = T_old * [(1 - alpha) + alpha / k]
    S     = T_old / T_new = 1 / [(1 - alpha) + alpha / k]

The book's worked example: `alpha = 0.6`, `k = 3` gives `1 / [0.4 + 0.6/3] = 1.67` - a
"substantial" improvement to a major part of the system, and the whole system moved by less
than 2x. The special case `k -> infinity` gives the hard ceiling `S_max = 1 / (1 - alpha)`:
the part you cannot improve is the ceiling on everything you can.

## Ceilings, computed

| alpha (share of total time) | k=2 | k=4 | k=10 | k -> infinity |
|---|---|---|---|---|
| 0.50 | 1.33 | 1.60 | 1.82 | 2.00 |
| 0.60 | 1.43 | 1.82 | 2.17 | 2.50 |
| 0.80 | 1.67 | 2.50 | 3.57 | 5.00 |
| 0.90 | 1.82 | 3.08 | 5.26 | 10.00 |
| 0.95 | 1.90 | 3.48 | 6.90 | 20.00 |
| 0.99 | 1.98 | 3.88 | 9.17 | 100.00 |

(Computed as `1 / ((1 - alpha) + alpha / k)`; the `alpha = 0.60, k = 3` entry reproduces the
book's `1.67`.)

## Decision rules

1. **If you are about to optimize, name `alpha` first, from a profile of this run.** Not
   "the loop looks hot" - the share of wall time actually spent there. Without `alpha` there
   is no decision, only a guess.
2. **If `alpha` is at or below about 0.2, do not do the work.** The absolute ceiling is 1.25x;
   at `alpha = 0.1` it is 1.11x. Say that and stop, before the afternoon is spent.
3. **If a requested speedup exceeds `1/(1 - alpha)`, the request is impossible without moving
   `alpha` itself.** Report the ceiling and what would have to change (the serial part, the
   I/O, the lock) instead of attempting the impossible.
4. **If the measured speedup of a change is far below Amdahl's prediction, your `alpha` was
   wrong.** Re-measure the profile. Do not double down on the same optimization.
5. **If `k -> infinity` on the part you are improving does not move the total, the part was
   not the bottleneck.** Every remaining second is in the `(1 - alpha)` term; go find it.
6. **If the profile says most of the time is in the kernel or in I/O, `alpha` for your code is
   small.** The target is the syscall/IO pattern (batch it, buffer it, make it sequential),
   not the loop body.
7. **Profile, then change exactly one thing, then re-measure with the same probe.** The book
   presents profiling as the tool that identifies the parts worth optimizing and warns that
   the process is trial-and-error, with small changes sometimes moving performance a lot
   (5.14, 5.14.1-5.14.2).
8. **If two candidates have similar `alpha`, take the one with the larger `k` at the same
   cost** - the table above is the whole argument: `alpha` buys the ceiling, `k` the approach
   to it.
