---
name: systems-under-the-hood
description: "Why code is slow or dies: the machine underneath."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos]
metadata:
  hermes:
    tags: [performance, memory, paging, linking, processes, cost-model]
    related_skills: [pipeline-worker, gatekeeper]
---

# Systems Under the Hood Skill

Distilled from Bryant & O'Hallaron, *Computer Systems: A Programmer's Perspective*
(2nd ed.). It is the mechanism layer, not a tour of the book: it turns "this is slow"
or "this died" into one decision, using the memory hierarchy as a cost model, locality
and demand paging, Amdahl's law, and the linking/loading/process boundary.

`devops/memory-limit-diagnostics` and `devops/container-runtime-diagnostics` are the
runbooks *above* this file — cgroup limits, ballooning, the host half. This skill is why
those numbers move. Do not restate them here, and do not read this file for a question
that the runbook already answers.

## When to Use

- Speed doesn't match the operation count: the data is living at a slower level than the code assumes.
- A process dies under memory pressure, RSS disagrees with what the code allocates, or the machine starts swapping.
- A profiling number must be turned into a decision *before* someone spends the afternoon on it.
- A symbol, loader, or segfault error appears between "build succeeded" and "line 1 runs".
- A zombie, an exit code you can't read, or a signal that seems ignored shows up.
- Don't use for: a bounded change that isn't slow; a pure algorithm-choice question that never moves data; a request to re-explain a chapter (the references are decision sets, not the textbook).

## Prerequisites

Nothing to read. To measure, `terminal` plus the probe set in
`references/cheatsheet.md`; the Linux-only probes there are labelled, and the cost model
and the laws apply unchanged wherever you are.

## Procedure

1. **Write the symptom as one sentence, with the number.** "10 s for a 10 MB scan", not "slow". Completion criterion: a time and a data size, or an exit code and a signal.
2. **Pick the row.** Match the symptom against the routing table below and read only that one reference. Completion criterion: you named the reference before opening it.
3. **Name the level before the algorithm.** Decide what level the working set actually lives at (cache, DRAM, SSD/disk, another host). Completion criterion: you can say what one access costs at that level, and it explains the measured time.
4. **Measure, don't re-derive.** Use the one probe for that row from `references/cheatsheet.md`. Completion criterion: a fresh number from this run, not a remembered one.
5. **Decide, then act.** For an optimization, compute the Amdahl ceiling first and stop if the ask is impossible; for a memory/paging problem, shrink the working set before tuning the loop; for a symbol/loader error, fix the binding, not the code. Completion criterion: the action is the one the rule named, and you can state what would have falsified it.
6. **Record the number after the change.** Same probe, same workload. Completion criterion: before/after from the same measurement, not an estimate.

## Routing

| Symptom | Read | The rule it settles |
|---|---|---|
| Slow, and the op count doesn't explain it | `references/memory-hierarchy.md` | Where the data lives sets the constant factor; fix the level or the access pattern before the algorithm |
| "A second pass would be too expensive" | `references/locality-and-paging.md` | Re-reading resident data is hits; a walk over a set larger than RAM is a paging problem, not an algorithm problem |
| "I optimized the hot loop and nothing moved" | `references/amdahl.md` | Compute the ceiling `1/(1-α)` before doing the work; below α≈0.2 the change is unwinnable |
| `undefined reference`, `cannot open shared object`, SIGSEGV before `main` | `references/linking-and-processes.md` | Symbol and loader errors are fixed where the symbol is bound, not in the source |
| A zombie, an exit code 137/143, a handler that never runs | `references/processes-and-signals.md` | What the OS guarantees (reaping, 128+signal, one pending signal per type) and what it does not |
| You need the number, now | `references/cheatsheet.md` | One probe per symptom, with its platform boundary |

Every reference file ends in a decision rule, not a summary: if the observation is X, do Y.

## Pitfalls

- **The level, not the loop, is usually the constant factor.** A DRAM miss is tens to hundreds of cycles and a disk access is milliseconds: no amount of loop tidying pays for a wrong level. Reordering for locality routinely beats a "faster" algorithm with random access.
- **Operations are not time.** An O(n) pass in cache order can lose to an O(n log n) sort-planned pass that reads sequentially, and it very often does.
- **A profile is a claim, not a proof.** Profile, then change one thing, then re-measure. The book's own method is profile-first (Ch 5.14); a change whose measured gain is far below Amdahl's prediction means your α was wrong.
- **RSS is not "allocated".** Demand paging materializes a page on first touch, so a large allocation that is never written is nearly free, and the first write to a large buffer is not.
- **"Slow" and "swapping" look identical from inside the process.** Only the probe distinguishes them; if the working set exceeds physical memory you are thrashing, and loop tuning cannot win (see `devops/memory-limit-diagnostics` for the cgroup/host limits above this mechanism).
- **A zombie cannot be killed.** It is already dead and awaiting `waitpid`; `kill -9` is a no-op that hides the real defect in the parent.
- **In a container, nobody reaps for you.** The book's guarantee that `init` (PID 1) reaps orphans assumes a real init; in a container PID 1 is your program.

## Verification

- The symptom has a number (time + data size, or exit code + signal) that came from this run.
- You named the level the working set lives at, and its cost explains the measurement.
- Any optimization was preceded by its Amdahl ceiling, and followed by the same probe on the same workload.
- Any symbol/loader/segfault diagnosis names the layer it was fixed in (compile, link, load, frame).
- Any memory diagnosis names the working set and the level it spilled to, not just a byte count.
