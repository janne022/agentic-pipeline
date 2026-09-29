---
name: abstraction-and-evaluation
description: "Build interpreters and choose lazy or strict evaluation."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [evaluation, interpreters, laziness, closures, streams]
    related_skills: [pipeline-worker]
---

# Abstraction and Evaluation

A program is defined by the rules that evaluate it, not by the syntax it is written in. These five
ideas let you design that layer on purpose: write a small evaluator when users need to configure or
extend behaviour, see where data and code swap places, decide whether work happens now or only when
a result is demanded, package state with the code that reads it, and keep an endless sequence from
materializing. No Scheme knowledge is needed — the vocabulary carried here is the vocabulary of
decisions.

## When to Use

- Designing a DSL, config format, rule engine, query builder, or template language: a user supplies
  text or data and your program decides what it means.
- Deciding whether a value, a query, or an include is built now or deferred until something asks.
- Debugging a pipeline that is slow, that holds more memory than its input, or that dies on input
  it should never have materialized.
- Deciding where configuration and per-request state live, and why a function can see a variable
  that is not in its argument list.
- Don't use for: which object gets constructed and how long it lives (`dependency-injection`); how
  data flows between systems and what consistency it carries (`data-intensive-design`); slice and
  folder layout (`vertical-slice-architecture`). Those boundaries are in *Related skills*.

## The five ideas

1. **The evaluator is the semantics.** The thing that interprets your input *is* the definition of
   what your input means. If you can describe it as rules over a data shape, the rules belong in one
   small explicit function (`evaluate(expr, env) -> value`) rather than as `if` branches spread over
   every call site. Design by editing that function; test it directly instead of testing the thirty
   callers.
2. **`eval` / `apply`: data and code are the same stuff.** Two procedures describe a language:
   `eval` — expression plus environment becomes a value — and `apply` — a procedure plus arguments
   becomes a value. A language written in its own terms is *metacircular*, and its point is that an
   evaluator is *just another program*: extend the language by editing the evaluator, not by adding
   a special case to the compiler. That is exactly what a plugin loader, template engine, macro
   system, or config interpreter is. It is also a trust boundary — see *Pitfalls*.
3. **Substitution, normal order, applicative order — the one real decision.** The *substitution
   model* (replace each parameter with its argument, then reduce) is a reasoning tool, not an
   implementation. *Normal order* — fully expand, then reduce — is demand-driven: an argument is
   evaluated only where it is needed. *Applicative order* — evaluate the arguments, then apply — is
   eager, and it is what nearly every language actually does. An unevaluated argument object is a
   **thunk**; a thunk that caches its result is *call-by-need*, one that recomputes is
   *call-by-name*. The engineering question underneath all of it: **do the work now, or only when a
   result is demanded?**
4. **Closures: the code carries its environment.** A procedure is not only its body — it is the body
   *plus the environment where it was created*, so it can reach variables that are not parameters
   and different calls can carry different settings. The decision: put configuration and private
   state in that captured environment instead of module-level scope, so two requests, tenants, or
   tests cannot share one mutable global.
5. **Streams: laziness as a design constraint.** A stream is a sequence whose tail is not computed
   when the sequence is built: the head is available now and the tail is a promise. Delay the tail
   and a producer/consumer loop that would otherwise recurse forever becomes legal. If the sequence
   is infinite, bigger than memory, or produced faster than it is consumed, make the pipeline
   pull-based, and make every consumer take one element at a time.

## Procedure: deciding eager versus deferred

Ask, in this order, and stop at the first line that answers:

1. **Is the result used at all?** Maybe never → defer. Always → eager is simpler.
2. **Is it used exactly once, immediately?** → do it eagerly and read the stack trace where the
   value is built.
3. **Is it used many times, or late?** → defer *and memoize* (call-by-need); a thunk with no cache
   recomputes the work on every force.
4. **Is it larger than memory, endless, or produced slowly?** → pull-based stream: head plus a
   promised tail, no full materialization anywhere.
5. **Name the force point.** Every delay needs exactly one place that actually forces it, and that
   place must be outside any loop.

| Situation | Eager | Deferred |
|---|---|---|
| Derived value used once, cheap | build it inline | — |
| Value possibly unused (an argument that may be ignored, a branch not taken) | — | thunk, forced where read |
| Value used many times | — | thunk **plus memoization** (call-by-need) |
| Paginated work (cursor / page 2 of an API) | only if the caller needs the whole set and it is bounded | generator or cursor: yield a page, fetch the next on demand |
| Deferred include / import | startup-critical code only | import lazily at first use to break a cycle or cut startup cost |
| Generator / async iterator | — | always: the body does not run until the first iteration |
| Streaming pipeline | only for a bounded, fully-consumed input | head + promised tail, bounded buffer, no unbounded collect |
| Rule, config, query, or template text | — | one evaluator over the parsed data, forced at the point of use |

## Pitfalls

- **A delay with no force point is work that never happens.** An unfetched promise, an unused thunk,
  a generator nobody iterates: the bug is silent, because absence of work looks like success.
- **A force inside a loop is eager work wearing a lazy costume.** This is the classic stream-loop
  bug: recurse through a *delayed* argument and force it only when the second element is genuinely
  needed. If the recursive call forces the argument it is passing down, the pipeline never streams.
- **Memoizing a stream keeps its head.** Call-by-need helps a value used many times and hurts an
  endless sequence, because the cache retains everything it has already produced.
- **One eager `.collect()` undoes the whole design.** Materializing an unbounded sequence at the
  last hop costs exactly what the laziness was meant to avoid.
- **Deferred errors surface at force time.** The failure appears where the thunk is forced, not where
  it was created — so name the force point, or the stack trace will not name the culprit.
- **Data-as-code without an allow-list is arbitrary code execution.** If a config file, template, or
  plugin feed can reach an `eval`-shaped entry point, write down explicitly what that entry point may
  build; a deny-list is not a boundary.
- **"Closure" has two senses.** The *closure property* — combining things yields a thing you can
  combine with the same operation — is about data hierarchies; a *captured lexical environment* is
  about procedures. Both are useful and they are not the same claim.

## Verification

- [ ] The rules that interpret user-supplied input live in one named function; callers pass data in
      and receive values back.
- [ ] Each call site's eager-versus-deferred choice is deliberate and statable in one sentence.
- [ ] Every deferred evaluation has a named force point, and it is not inside a loop.
- [ ] A possibly-unused computation is deferred; a used-many-times deferred computation is memoized.
- [ ] No hop of a stream pipeline materializes an unbounded sequence.
- [ ] Any `eval`-shaped entry point has a written allow-list of what it is permitted to build.
- [ ] Configuration and per-request state travel in the environment of the function that reads them,
      not in module-level scope.
- [ ] Any claim you take as source-grounded is backed by a section receipt in the reference below.

## References

| Reference | The decision it carries |
|---|---|
| `references/evaluator-pattern.md` | Turn rules over text/data into one small evaluator, and design a DSL, config, rule, or template language around it. |
| `references/data-as-code.md` | Where the data/code line sits, what `eval`/`apply` and quotation buy, and why the entry point needs an allow-list. |
| `references/lazy-vs-strict.md` | Substitution, normal versus applicative order, thunks and memoization, and the eager-versus-deferred call-site choice. |
| `references/closures.md` | The code-plus-environment pair, and packaging configuration and private state instead of module scope. |
| `references/streams.md` | Head plus promised tail, the loop that needs delay, and keeping an endless sequence from materializing. |

## Related skills

- `dependency-injection` — owns which object gets built and how long it lives. This skill owns what a
  program *means*: the rules of evaluation.
- `data-intensive-design` — owns how data flows between systems and what consistency it carries.
  This skill decides *when* work is performed; that one decides *how* the data moves.
- `vertical-slice-architecture` — build a small complete system before a general one, which is the
  same instinct as a small evaluator. Reach for it for slice and folder layout; do not merge the two
  concerns.
