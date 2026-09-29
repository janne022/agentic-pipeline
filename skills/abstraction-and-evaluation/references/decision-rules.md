# Evaluation decisions

Decision rules, not a chapter summary. Every table answers "which one do I pick
here", and each rule is traceable to a section of *Structure and Interpretation
of Computer Programs*, 2nd ed.

## Order: applicative or normal

Applicative order evaluates the arguments, then applies the procedure; normal
order hands the unevaluated argument to the procedure and evaluates it only if
the procedure needs the value (SICP 1.1.5, 4.2.1, 4.2.2).

| Situation at the call site | Order | Shape in ordinary code |
|---|---|---|
| argument is always used and cheap | applicative | call the function, pass the value |
| argument may be unused (error path, fallback, else-branch) | normal | pass a thunk: a zero-argument callable |
| argument is expensive and the result may be cached | normal | delay, recompute only on a miss |
| argument is expensive and reused within one call | normal, memoized (call-by-need) | delayed object that stores its first value |
| side effect must happen exactly once | applicative | compute the value once, pass the value |
| side effect must happen even if nobody reads the result | applicative | never wrap it in a thunk |
| source cannot be drained (huge, live, infinite) | normal | generator or async iterator, forced per item |

Rule: **applicative by default; delay when the argument may be unused, is
expensive, or comes from a source that cannot be drained — and name the one place
that forces it.** SICP's own note is that normal order is "an extremely valuable
tool" while remaining the harder of the two to reason about, because the moment
assignment (mutable state) is in the language, delaying changes observable
behaviour (SICP 1.1.5, footnote 16; 4.2.2).

## Where eager work hides in a pipeline

| Symptom | What got evaluated early | Move |
|---|---|---|
| slow endpoint whose SQL is a full scan then `LIMIT 10` | the whole result set, before the slice | push the limit into the query; yield rows |
| list endpoint loads every row into memory | `.all()` where iteration would fit | iterate lazily, force once at the serializer |
| one query per row after loading a collection | a lazy relation forced once per row | force it at the boundary, once, then stay strict |
| a queued job's side effect never runs | the effect was wrapped in a thunk nobody forced | do it eagerly, or force it explicitly |
| a side effect runs twice per request | an unmemoized delayed object forced twice | memoize it, or compute once and pass the value |
| test suite green, feature broken | nothing in the test forced the lazy path | force it in the test and assert the value |
| response streams nothing until complete | the producer materialized before the stream | yield per item, await per item |

Rule: **find the deepest point where the whole result is still not needed and
push the boundary down to it; everything above that point may stay strict.**

## Packaging: environment or module scope

| Need | Use | Why |
|---|---|---|
| per-request config, handler, test double | a closure over the config | the value carries the bindings it needs |
| one process-wide constant | module-level value | there is no per-instance variation to carry |
| state two callers must observe | an explicit object holding the state | a closure hides the state from the other caller |
| the same code under two configurations, side by side | two closures, built once each | each instance carries its own environment |
| behaviour that must be replaced in a test | parameter, defaulted to the real implementation | the substitution point is the argument list |

Rule: **a closure is the packaging primitive — it bundles code with the
environment it was defined in (SICP 3.2.2-3.2.4). Reach for module scope only
when there is genuinely one instance.**

## Evaluator or plain data

| Input shape | Build | Why |
|---|---|---|
| one fixed format with a handful of cases | data plus a match | an evaluator adds a language you must then document |
| user-authored rules that combine | an evaluator: classify, then apply | the semantics will grow; the `eval`/`apply` split is the extension point |
| templates with placeholders | a tiny evaluator over an expression tree | classification and application are the two hooks you need |
| plugins selected by name | a dispatch table keyed by name | the table is also the allow-list, so it is the security boundary |
| a query language assembled at runtime | an evaluator that returns a value, not a string | building text and re-parsing it is data-as-code with no validator |

Rule: **write the evaluator when the set of legal forms will grow; otherwise
keep the forms as data.** An evaluator written for a fixed format is a language
nobody asked for, and its allow-list is usually the part that goes stale.

## Chains and streams

| Source | Shape | Force point |
|---|---|---|
| bounded and small | list | immediately, at the call |
| bounded and large | generator | the consumer's loop |
| unbounded or live | async generator with backpressure | one item per await |
| consumed more than once | materialize, or memoize the delayed object | once, at the first consumer |
| needs the whole thing before deciding (sort, aggregate) | list, explicitly | at the sort or aggregate |

Rule: **a chain is a delayed list — the head is known, the tail is a promise
(SICP 3.5.1). Delay the tail; never delay a step that must observe every item
anyway.**

## Errors at the boundary

| Input | Behaviour |
|---|---|
| value outside the allow-list | structured error naming the rejected form; no evaluation |
| expression that fails midway | error naming the expression and the environment it was evaluated in |
| delayed value forced twice without memoization | documented per site: either repeat the work, or memoize |
| a source that raises while being consumed | let it propagate; do not swallow it to keep a stream "lazy" |

Rule: **validate against the allow-list before evaluating, and fail with the
form's name.** A traceback raised from inside an evaluator leaks the host
language and the internal shape of the thing you abstracted.
