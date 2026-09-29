# Lazy versus strict: when work happens

> This alternative "fully expand and then reduce" evaluation method is known as normal-order
> evaluation, in contrast to the "evaluate the arguments and then apply" method that the interpreter
> actually uses, which is called applicative-order evaluation.
> — SICP §1.1.5 The Substitution Model for Procedure Application, epub `index_split_008`

The *substitution model* is the reasoning tool: "to apply a compound procedure to arguments,
evaluate the body of the procedure with each formal parameter replaced by the corresponding
argument" (§1.1.5, `index_split_007:617`). It explains procedure application, and SICP says plainly
that "the purpose of the substitution is to help us think about procedure application, not to
provide a description of how the interpreter really works" (`:661`).

Two orders follow from it:

| Order | Rule | Consequence |
|---|---|---|
| **Applicative** | evaluate the arguments, then apply | arguments are evaluated even if unused — eager |
| **Normal** | fully expand, then reduce | an argument is evaluated only where it is needed — demand-driven |

Normal-order languages "delay evaluation of procedure arguments until the actual argument values are
needed", and delaying "until the last possible moment" is called *lazy* evaluation (§4.2.1 Normal
Order and Applicative Order, `index_split_033:1513`–`:1515`). Strictness vocabulary: "if the body of
a procedure is entered before an argument has been evaluated we say that the procedure is
**non-strict** in that argument" (§4.2.2, `index_split_033:1551`).

The delayed argument is not evaluated at all at the call. It is "transformed into [an object] called
[a] thunk", which must contain "the argument expression and the environment in which the procedure
application is being evaluated" — everything needed to produce the value later (§4.2.2,
`index_split_033:1621`–`:1627`). A thunk that caches its first result is *call-by-need*; one that
recomputes on every force is *call-by-name* (§4.2.2, `index_split_033:1655`).

Once the language has assignment, substitution is no longer an adequate model: the environment model
replaces it (§3.2 The Environment Model of Evaluation, `index_split_022:1287`, `:1299`). The
practical warning that follows: with mutable state, delaying evaluation changes *observable*
behaviour, so a deferred choice must be a deliberate one.

## Decision rule — applicative or normal

| Situation at the call site | Order | Shape in ordinary code |
|---|---|---|
| argument is always used and cheap | applicative | call the function, pass the value |
| argument may be unused (error path, fallback, else-branch) | normal | pass a zero-argument callable |
| argument is expensive and the result may be cached | normal | delay; compute on demand, cache on first use |
| argument is expensive and reused within one call | normal, memoized (call-by-need) | delayed object that stores its first value |
| side effect must happen exactly once | applicative | compute the value once, pass the value |
| side effect must happen even if nobody reads the result | applicative | never defer it |
| source cannot be drained (huge, live, infinite) | normal | generator or async iterator, pulled per item |

Rule: **applicative by default; defer when the argument may be unused, is expensive, or comes from a
source that cannot be drained — and name the one place that forces it.**

## Decision rule — where eager work hides in a pipeline

| Symptom | What got evaluated early | Move |
|---|---|---|
| slow endpoint whose query fetches everything then takes ten | the whole result set, before the slice | push the limit into the query; yield rows |
| list endpoint loads every row into memory | a materialising call where iteration would fit | iterate lazily, materialise once at the serializer |
| one query per row after loading a collection | a deferred relation forced once per row | force it once at the boundary, then stay strict |
| a queued job's side effect never runs | the effect was deferred and nobody forced it | do it eagerly, or force it explicitly |
| a side effect runs twice per request | an unmemoized delayed object forced twice | memoize it, or compute once and pass the value |
| tests green, feature broken | nothing in the test forced the lazy path | force it in the test and assert the value |
| response streams nothing until complete | the producer materialised before the stream | yield per item, await per item |

Rule: **find the deepest point where the whole result is still not needed and push the boundary
down to it; everything above that point may stay strict.**

## Modern applications (not SICP)

- **Deferred includes and imports** — startup-critical code loads eagerly; a heavy module is
  imported at first use to break a cycle or cut startup cost. The import is the thunk.
- **Paginated queries and cursors** — a page is a forced value, the next page is a promise. The
  decision is which page gets fetched before anyone asks.
- **Generators and async iterators** — the body runs only on the first pull; a deferred computation
  that recomputes unless the caller memoizes it.
- **Pipelines** — the classic eager-work trap is a single materialising step at the end of a lazy
  chain (see `streams.md`).

**Boundary:** this reference decides *when* work is performed (deferred value versus eager value).
How data moves between systems and what consistency it carries is `data-intensive-design`.

## Receipts

| Claim | Section heading | EPUB member |
|---|---|---|
| substitution model statement; substitution is a reasoning tool, not an implementation | §1.1.5 The Substitution Model for Procedure Application | `index_split_007` :617, :661 |
| normal-order vs applicative-order definitions | §1.1.5 | `index_split_008:65`–`:69` |
| normal order delays arguments; "lazy evaluation"; non-strict | §4.2.1 Normal Order and Applicative Order; §4.2.2 | `index_split_033` :1513–:1515, :1551 |
| thunks carry the expression and the environment; memoization is call-by-need vs call-by-name | §4.2.2 An Interpreter with Lazy Evaluation | `index_split_033` :1621–:1627, :1655 |
| the environment model replaces substitution once assignment exists | §3.2 The Environment Model of Evaluation | `index_split_022` :1287, :1299 |
