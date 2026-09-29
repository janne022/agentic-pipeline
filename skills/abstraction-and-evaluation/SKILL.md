---
name: abstraction-and-evaluation
description: Decide lazy or strict before you build the evaluator.
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [design, interpreters, evaluation, laziness, streams]
    related_skills: [pipeline-worker, repo-graph]
---

# Abstraction and Evaluation Skill

Distilled from Abelson, Sussman and Sussman, *Structure and Interpretation of
Computer Programs*, 2nd ed. (MIT Press, 1996), from the sections that carry a
design idea: 1.1.5, 2.1.2, 2.1.3, 3.2.2-3.2.4, 3.5.1-3.5.4, 4.1.1-4.1.5,
4.2.1-4.2.3. The rest of that book is a Scheme course; none of it is repeated
here and no Scheme is required to use this.

The single question it answers: **when does the work happen — now, or only when
someone uses the result?** Every abstraction this pipeline builds (config
loader, rule engine, query builder, plugin registry, template, generator) is an
evaluator with that boundary somewhere inside it. This skill puts the boundary
where you mean it instead of inheriting it from a library default.

## When to Use

- Designing a config format, DSL, rule engine, query builder, template engine or
  plugin loader: write the tiny evaluator first, then build on it (4.1, 4.1.5).
- Deciding whether to compute a value now or when it is consumed — a paginated
  query, a deferred include, a cache, a stream (1.1.5, 4.2.1, 4.2.2).
- Building a stage over data that may be huge, slow or unbounded (3.5.1).
- Packaging configuration or state together with the code that uses it
  (3.2.2, 3.2.4).
- Don't use for: object construction and lifetime — the `dependency-injection`
  skill owns that; or systems-level streaming and consistency trade-offs — the
  `data-intensive-design` skill owns that framing. This is the language-level
  evaluation story.

## Prerequisites

None. No Scheme toolchain and no install step; the decision tables are in
`references/decision-rules.md`.

## Procedure

1. **Write the evaluator that defines the semantics.** Before a general
   mechanism, write the smallest complete `expression + environment -> value`
   function, split in two: `eval` classifies an expression, `apply` applies an
   operator to operands that are already values (4.1.1). SICP calls this
   *metacircular* — an evaluator written in the language it defines (4.1).
   Completion: you can state the two-part rule (evaluate the subexpressions,
   then apply the operator) in two sentences, and the code has those two
   functions and nothing else.
2. **Draw the data/code line explicitly.** Decide which inputs are inert data
   and which values are programs, and say which constructors and selectors
   define a value — that boundary is an abstraction barrier (2.1.2, 2.1.3). If a
   program can be assembled at runtime, write down which values are legal
   programs (4.1.5: programs are data, which is what makes `eval` a universal
   machine). Completion: the allow-list is written in the code, not implied by
   it.
3. **Choose the evaluation order at each call site.** Applicative order
   evaluates the arguments before the call; normal order delays them until the
   value is needed (1.1.5, 4.2.1). Default to applicative. Delay when the
   argument may be unused, is expensive, or is a source that cannot be drained.
   Completion: every delayed site has exactly one named force point.
4. **Package with the environment, not with globals.** A procedure that carries
   its environment — the bindings for the names in its body that it did not
   define — is configuration and behaviour in one value (3.2.2, 3.2.4). Use that
   for per-request config, handlers and test doubles instead of module-level
   state. Completion: the value can be built twice with different configuration
   and both instances work at the same time.
5. **For sequences, build the head and promise the tail.** A stream is a
   delayed list: the first element is built, the rest is not computed until
   something forces it (3.5.1). Use that shape whenever the length is unknown.
   Completion: nothing in the producing path runs before the consumer asks.
6. **Name the failure mode of each delay.** A delayed effect nobody forces never
   happens; a delayed effect forced twice happens twice unless it is memoized
   (3.5.4, 4.2.2). Decide per site which of the two you want. Completion: each
   delayed site is marked forced-once, memoized, or accepted-maybe-never.

## References

| Reference | Read when |
|---|---|
| `references/decision-rules.md` | you are choosing the evaluation order, the packaging form, or whether a sequence should be lazy — it holds the decision tables and the concrete pipeline cases |

## Pitfalls

- **Delayed means "maybe never".** A thunk wrapped around a side effect (an
  email, a write, a metric) is not a deferred guarantee (3.5.4). If the effect
  must happen, do it eagerly.
- **Applicative order surprises helpers.** SICP's `unless` example: an operator
  handed both the usual and the exceptional value evaluates both, so the
  exceptional branch runs before the check does (4.2.1). Any "value or default"
  helper must take a thunk for the default.
- **A lazy path no test forces is untested.** A test that builds the generator
  and asserts nothing proves nothing.
- **Eager pagination cancels laziness.** Fetching every row and then slicing the
  first ten is strict evaluation wearing a lazy API.
- **Do not build an evaluator where data plus a match would do.** An evaluator
  is for semantics that will grow; for five fixed cases the table is smaller and
  clearer.
- The book's `closure` (2.2) is the closure *property* — combining data yields
  data. It deliberately does not use the word for a procedure's captured
  environment, which it describes with the environment model (3.2). Say
  "environment" when that is what you mean.

## Verification

- The boundary is named: for each site you can say *now* or *on use*, and if on
  use, what forces it.
- One runnable check per lazy path: a test that forces it and asserts the value,
  or the number of times the producer ran.
- For an interpreter-shaped layer: feed it a value outside the allow-list and
  assert a structured error, not a traceback.
- Check `repo-graph` before adding a second evaluator; reuse the one already
  there.
