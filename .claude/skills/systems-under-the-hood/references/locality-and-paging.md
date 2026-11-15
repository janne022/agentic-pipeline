# Locality and demand paging

Source: Bryant & O'Hallaron, *CS:APP* 2nd ed., Ch. 6.2, 6.5, 6.6.3, 9.3-9.4.

## Locality

Programs with good locality have lower miss rates and run faster. The book's own version of
the rule (6.5, 6.6.3):

- **Temporal locality**: use a data object as often as possible once it has been read.
- **Spatial locality**: read data objects sequentially, with stride 1, in the order they are
  stored in memory.

The quantitative form matters for decisions: for a cache with block size `B` bytes, a
stride-`k` reference pattern (in words) costs an average of `min(1, wordsize*k/B)` misses per
iteration, minimized at `k = 1`. Concretely, with a 4-word block and a cold cache, a stride-1
scan hits on **three of every four** references - the best a cold cache can do (6.5).

## Demand paging

Virtual memory is a cache whose blocks are *pages*, with DRAM as the cache and disk as the
backing store. On a page-table miss the hardware raises a **page fault**; the kernel's
handler picks a victim page, writes it back if it was modified, copies the wanted page in,
updates the entry, and restarts the faulting instruction - which now hits (9.3.4). All modern
systems use **demand paging**: a page is brought in at the moment it is first touched, never
before (9.3.4).

Paging is the reason a large program can run on a smaller machine: although the pages a
program references over its whole run may exceed physical memory, at any instant it tends to
work on a smaller **working set** (resident set). Once that set is resident, references hit
and there is no further disk traffic. If the working set is larger than physical memory the
program **thrashes** - pages swapped in and out continuously - and its performance collapses
(9.3.6). The book's own instruction for that symptom: a program whose performance slows to a
crawl should be considered a candidate for thrashing.

`getrusage` reports the page-fault counts (9.3.6 aside), which is how you tell "slow" from
"paging" without guessing.

Separate address space per process also means: linking and loading are simplified, shared
pages can be mapped into many processes at once, and every process gets the same uniform
memory image regardless of where it really sits in physical memory (9.4).

## Decision rules

1. **If a proposed change adds a second pass over the same data and someone objects that it
   is too expensive, measure residency first.** A sequential re-read of data still in cache
   or still resident costs hits; the second pass is close to free when the working set fits.
2. **If a run is slow, `getrusage` shows major faults climbing, and RSS is near the working
   set size, it is thrashing - not an algorithmic defect.** Shrink the working set (stream,
   partition, block the iteration, spill to a store that pages for you) or add memory. Tuning
   the loop cannot beat on-demand paging.
3. **If allocation returns instantly but the first write into the region is slow, that is
   demand paging working as designed.** Pages are materialized on first touch; the cost
   appears at the write, not at `malloc`/`calloc`. Never reason about "memory used" from the
   size of an allocation.
4. **If RSS is far below the machine's RAM and the process was still OOM-killed, the pager is
   not the story.** That is a cgroup or host limit: read `devops/memory-limit-diagnostics`
   (limits, ballooning) and `devops/container-runtime-diagnostics` (the host half). This file
   is the mechanism *inside* those numbers; do not restate their runbook.
5. **If a random walk touches more distinct pages than fit in physical memory, every first
   touch is a fault.** Bound the walk (external sort, block-ordered iteration, an on-disk
   index) or map the file and let the kernel page it (`mmap`, 9.8.4) instead of reading it
   into a heap buffer.
6. **If a large pool is allocated and left mostly untouched, it is mostly free.** Expect RSS
   to stay small and judge the process by RSS, not by the allocation size.
7. **If a workload re-reads the same table in a hot loop and the table fits in cache, the
   second and later reads are temporal-locality hits.** Then the optimization target is the
   *first* read and its stride, not the loop trip count.
