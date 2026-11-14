# The memory hierarchy as a cost model

Source: Bryant & O'Hallaron, *CS:APP* 2nd ed., Ch. 6.1-6.3, 9.3.1, 9.6.2.
Every fact below is from the extracted text of that book (see `README` of this card's PR
for the extraction receipt). Nothing here is a latency table invented from memory.

## The model in one paragraph

Each level of the hierarchy is a cache for the level below it: level *k* holds copies of a
subset of the blocks of level *k+1*, and data always moves in **block-sized** transfers.
Blocks get larger as you go down (a word between registers and L1; 8-16 words between L1
and L2; hundreds to thousands of bytes between DRAM and disk) because the lower levels have
longer access times and the larger block amortizes them. Because well-written programs have
locality, most references are served at the top of the hierarchy, and the system behaves as
if it ran at the speed of the top level at the cost and capacity of the bottom one (6.3.1,
6.7).

The measured anchors the book gives, verbatim in spirit:

- **SRAM** is faster, denser-expensive, needs no refresh; **DRAM** is cheaper and must be
  refreshed, losing its charge within roughly 10-100 ms - long, only because clock cycles
  are measured in nanoseconds (6.1.1).
- **Rotating disk**: access is seek + rotational latency + transfer; average seek is
  typically **3-9 ms** and the worst case can be **20 ms** (6.1.2).
- **SSD**: sequential reads and writes are comparable, but when blocks are accessed in
  random order **writing is an order of magnitude slower than reading** (6.1.3).
- **Address translation**: fetching a page-table entry from memory costs **tens to hundreds
  of cycles**; if the entry is in L1 it is one or two cycles, and the TLB exists to make the
  hit the usual case (9.6.2).
- DRAM caches always use **write-back**, not write-through, and a far more sophisticated
  replacement policy than hardware SRAM caches, precisely because the miss penalty (a disk
  access) is so large (9.3.1).

The consequence the book draws is the point of this file: the effective rate a program can
access memory **is not a single number**; it varies by orders of magnitude with locality
("the memory mountain", 6.6.3). So a constant factor in a runtime is usually a statement
about *where the data was*, not about how many operations the source performed.

## Decision rules

1. **If the measured time is not explained by the operation count, attribute it to the level
   before you touch the algorithm.** Compare the working set against the level it fits: a
   cache hit is a few cycles, a DRAM miss is tens to hundreds, a disk access is milliseconds.
   No algorithmic constant survives being wrong about the level.
2. **If a data structure is traversed randomly and does not fit in DRAM, budget a
   storage-device access per distinct block touched.** Then reorder (sort by key, iterate by
   block, build an index) *before* micro-optimizing the loop body. Reordering to stride-1 is
   the change that moves this number.
3. **If two designs differ by fewer operations but one has stride-1 access and the other
   random access, take stride-1.** When they are close, measure seconds, not operations.
4. **If writes dominate on SSD, expect roughly 10x the read cost for random writes** and
   batch them into sequential blocks (log-structured append, write-ahead batching) rather
   than tuning the write call itself.
5. **If the whole data set fits in a level, only the first touch is a miss.** Then the
   question is not "how much data" but "what is the working set" - i.e. how much of it is
   re-touched before it is evicted.
6. **If the level you are on is DRAM and you are choosing a replacement/eviction policy:
   prefer write-back and be generous with retention**, because the miss below it costs ~10^5
   times a cycle rather than ~10^2.
7. **If a claim about performance names only a complexity class, it is incomplete.** Ask
   for the level and the access pattern; those set the constant factor that decides the
   wall-clock answer.

## Probes

`perf stat -e cache-references,cache-misses,page-faults` (Linux), `/proc/meminfo`,
`vmstat 1`, and `/usr/bin/time -v` are in `cheatsheet.md` with their platform boundaries.
