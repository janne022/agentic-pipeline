# Processes, threads, and signals

Source: Bryant & O'Hallaron, *CS:APP* 2nd ed., Ch. 8.2-8.5 and 12.3-12.4.

## What the OS guarantees

**A process** is a running instance of a program with a private address space (8.2.3), mode
switching between user and kernel (8.2.4), and a context switch that saves and restores the
running context (8.2.5).

**Reaping (8.4.3).** When a process terminates, the kernel does not remove it: it stays in a
terminated state until the parent reaps it with `waitpid`, at which point the exit status is
handed over and the process ceases to exist. A terminated process not yet reaped is a
**zombie**, and the book is explicit that even though it is not running it still consumes
system memory resources. If the parent exits first, `init` (PID 1) reaps the orphan.

**Signals (8.5.1).** Delivery is two steps: the kernel *sends* (either a system event or
`kill`), and the destination *receives* - it can ignore, terminate, or catch it in a
user-level handler. A signal sent but not yet received is **pending**, and at any instant
there is **at most one pending signal of a given type**.

**Threads (12.4.1).** Each thread has its own thread context: thread ID, stack, stack
pointer, program counter, condition codes, and registers. It shares the rest - the entire user
virtual address space (text, data, heap, shared libraries) and the open file set. The book's
formulation is the useful one: **registers are never shared; virtual memory is always
shared.** Thread stacks live in the shared stack area and are *not* protected from other
threads, so a pointer that escapes is enough.

## Decision rules

1. **If `ps` shows `defunct`/`<defunct>` or a growing zombie count, the parent is not
   reaping.** `kill -9` on a zombie is a no-op - it is already dead. Fix it in the parent
   (`waitpid`, or SIGCHLD handling); the leak is the parent's bookkeeping, not the child.
2. **If a container "has zombies" and PID 1 is your application, nobody reaps for you.** The
   book's guarantee assumes a real `init`; in a container the reaper is whatever runs as PID 1,
   so a process that forks and never waits (`SIGCHLD` at `SIG_IGN`, or a supervisor that does
   not reap) accumulates them.
3. **If you see exit code 137 or 143, read it as `128 + signal`:** 143 = SIGTERM(15), 137 =
   SIGKILL(9) - the latter usually the OOM killer. That distinction is the difference between
   "we asked it to stop" and "the kernel killed it"; check `devops/memory-limit-diagnostics`
   for the limits that produce 137.
4. **If a handler "did not run" or ran once for many signals, remember coalescing:** at most
   one signal of a type is pending, so N sends can collapse into one delivery. Count events
   in the sender, never infer them from handler invocations.
5. **If signal handling is misbehaving, look at the destination's disposition, not the
   sender's intent.** Whether a signal terminates, is ignored, or is caught is a property of
   the receiving process (set by its own handlers, and inherited across fork/exec within the
   rules); a sender cannot force a catch, and `SIGKILL`/`SIGSTOP` cannot be caught at all.
6. **If two units of work share a variable, they need explicit synchronization.** Registers
   are never shared and memory always is, so shared state is exactly the memory both can
   reach - and a thread's stack is reachable if a pointer to it escapes. "It works on my
   machine" between a reader and writer is the missing mutex, not timing luck.
7. **If a thread blocks while the process is "idle", the process is not stopped.** Threads
   share the address space, so one blocked thread's work is independent of another's; and a
   signal delivered to the process runs a handler in *some* thread's context, not necessarily
   the one you sent it to.
8. **If thread stacks are suspected, remember they are not protected from each other.** A
   stack-local address handed to another thread is a live pointer into shared memory; the
   "private" stack is a convention, not an enforcement.
