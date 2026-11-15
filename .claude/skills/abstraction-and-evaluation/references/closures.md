# Closures: code that carries its environment

> In the environment model of evaluation, a procedure is always a pair consisting of some code and a
> pointer to an environment.
> — SICP §3.2 The Environment Model of Evaluation, epub `index_split_022`

A procedure is not only its body. Procedures "are created in one way only: by evaluating a
λ-expression", and the environment part of the resulting pair is *the environment in which the
λ-expression was evaluated* (§3.2, `index_split_022:1377`–`:1381`). Applying the procedure builds a
frame whose enclosing environment is that captured environment (`:1469`–`:1487`). The captured
environment is why a function can read a variable that is not in its argument list, why two
instances of the same code can carry different settings, and why private state stays private.

The metacircular evaluator implements the pair the same way: a procedure object is built from the
parameters, the body, and the environment (§4.1.3, `index_split_033:301`).

## Two senses of "closure" — do not conflate them

| Sense | What it is | Receipt |
|---|---|---|
| **Closure property** | "an operation for combining data objects satisfies the closure property if the results of combining things with that operation can themselves be combined using the same operation" — it is about *data hierarchies* | §2.2 Hierarchical Data and the Closure Property, `index_split_012:605`–`:609` |
| **Captured lexical environment** | code plus the environment of its creation — it is about *procedures* | §3.2, `index_split_022:1377`–`:1381` |

The book uses only the first sense and says so explicitly: "A closure is an implementation technique
for representing procedures with free variables. We do not use the word 'closure' in this second
sense in this book." — footnote to §2.2, `index_split_012:625`. Both are useful; they are different
claims, and a design discussion that mixes them argues past itself.

## Decision rule — environment or module scope

| Need | Use | Why |
|---|---|---|
| per-request config, handler, test double | a closure over the config | the value carries the bindings it needs |
| one process-wide constant | module-level value | there is no per-instance variation to carry |
| state two callers must observe | an explicit object holding the state | a closure hides the state from the other caller |
| the same code under two configurations, side by side | two closures, built once each | each instance carries its own environment |
| behaviour that must be replaced in a test | a parameter, defaulted to the real implementation | the substitution point is the argument list |

Rule: **a closure is the packaging primitive — it bundles code with the environment it was defined
in. Reach for module scope only when there is genuinely one instance.** Module-level mutable state
shared across requests is the failure this decision exists to prevent.

## Modern applications (not SICP)

- **Per-request and per-tenant configuration** — the request's settings live in the environment of
  the functions that read them, not in a shared global.
- **Factories and middleware** — a function that takes config and returns a function captures that
  config without an object per configuration.
- **Handler and callback registration** — the registered function keeps the environment it was
  registered in, which is why registration order and definition site matter.
- **Test doubles** — the substitution point is a parameter or a captured environment, not a
  process-wide swap.

**Boundary:** which object gets constructed, its lifetime, and the wiring of the composition is
`dependency-injection`; this reference is only the mechanism by which code retains the bindings it
reads.

## Receipts

| Claim | Section heading | EPUB member |
|---|---|---|
| a procedure is a pair of code and a pointer to an environment; created only by evaluating a λ-expression | §3.2 The Environment Model of Evaluation | `index_split_022` :1377–:1381 |
| application extends the procedure's own environment part | §3.2 | `index_split_022` :1469–:1487 |
| the metacircular procedure object (parameters, body, environment) | §4.1.3 Evaluator Data Structures | `index_split_033:301` |
| the closure property definition | §2.2 Hierarchical Data and the Closure Property | `index_split_012` :605–:609 |
| the book disclaims the lexical-closure sense of the word | footnote to §2.2 | `index_split_012:625` |
