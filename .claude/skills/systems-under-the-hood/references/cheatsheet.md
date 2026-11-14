# Cheatsheet: one probe per symptom

Numbers come from the book's own text (CS:APP 2nd ed., Ch. 6, 9.6.2); they are order-of-
magnitude anchors for a *decision*, not a specification for your host. Measure your host
before quoting it.

## The anchors

| Level (top to bottom) | What one access costs | Grounded in |
|---|---|---|
| Register / L1 hit, TLB hit | one or two cycles | 9.6.2 |
| PTE fetched from memory (address translation) | tens to hundreds of cycles | 9.6.2 |
| DRAM (main memory) | far below the disk gap; refresh interval 10-100 ms while a cycle is nanoseconds | 6.1.1 |
| SSD, random read | an order of magnitude cheaper than a random write | 6.1.3 |
| Rotating disk | average seek 3-9 ms, worst case 20 ms, plus rotational latency and transfer | 6.1.2 |
| Another host (network) | the slowest level, and the one page caches are for | 6.3.1 |

The book's point stands over any table: the effective access rate "is not characterized by a
single number" but varies by orders of magnitude with locality (the memory mountain, 6.6.3).

## Probes

Portable first, then the platform-specific ones, each labelled.

| Question | Probe | Platform |
|---|---|---|
| Where did the wall-clock time go? | `terminal(command="time <cmd>")`, or the project's own profiler | all |
| Is the process paging? | `ru_minflt`/`ru_majflt` from `getrusage` (the book's own pointer, 9.3.6) | POSIX |
| Resident set vs allocation | `/proc/<pid>/status` (`VmRSS`), `/proc/<pid>/smaps_rollup` | Linux |
| Is the machine swapping? | `vmstat 1` (`si`/`so`), `free -m` | Linux |
| One command's RSS/faults | `/usr/bin/time -v <cmd>` (`Maximum resident set size`, `page faults`) | Linux |
| Cache behaviour | `perf stat -e cache-references,cache-misses,page-faults <cmd>` | Linux |
| Which shared libraries resolved | `ldd <bin>`, `readelf -d <bin>`, `otool -L <bin>` | Linux / macOS |
| Symbol layer | `nm`, `readelf -s <obj>` (`U` = undefined, `T` = defined text) | Linux |
| Thread stack budget | `ulimit -s`, or the attribute used to create the thread | POSIX |
| Signal/exit code | `echo $?` -> read as `128 + signal` (143 = SIGTERM, 137 = SIGKILL) | all |

## Decision rules

1. **If the op count does not explain the time, name the level the working set lives at
   before touching the algorithm** (`memory-hierarchy.md`).
2. **If a second pass over the same data is rejected as too expensive, measure residency
   first** - a re-read of resident data is hits (`locality-and-paging.md`).
3. **If major page faults climb while RSS tracks the working set size, treat it as
   thrashing**: shrink the working set, do not tune the loop (`locality-and-paging.md`).
4. **If a process was OOM-killed while RSS sat below the machine's RAM, it is a cgroup or
   host limit, not the pager** (`devops/memory-limit-diagnostics`).
5. **If you are about to optimize and cannot state `alpha` from a profile, stop and profile**
   (`amdahl.md`).
6. **If `alpha` is at or below ~0.2, decline the optimization**: the ceiling is 1.25x
   (`amdahl.md`).
7. **If the error is `undefined reference`, fix the link-line order, not the source**
   (`linking-and-processes.md`).
8. **If a binary fails at load time with a missing/mis-relocated library, fix the loader
   layer** - rpath, library path, or position-independent code (`linking-and-processes.md`).
9. **If SIGSEGV arrives before `main`, or the faulting address is 0, suspect relocations or
   the frame, not the source line** (`linking-and-processes.md`).
10. **If zombies accumulate, reap in the parent** - `kill` cannot help, and in a container
    PID 1 reaps nothing unless it is written to (`processes-and-signals.md`).
11. **If you see exit 137/143, read it as `128 + signal`** before deciding who stopped the
    process (`processes-and-signals.md`).
