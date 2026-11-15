# Streams: head plus a promised tail

> From an abstract point of view, a stream is simply a sequence.
> — SICP §3.5 Streams, epub `index_split_029`

A stream is a sequence whose tail is not computed when the sequence is built. The head is available
now; the tail is a promise. Built this way, streams let a program "model systems that have state
without ever using assignment or mutable data" (§3.5, `index_split_029:957`), and delayed evaluation
"enables us to represent very large (even infinite) sequences as streams" (`:953`).

The construction is a pair of a first element and a delayed rest:

```
stream  = (head_value, deferred_tail)   -- the head is computed at build time
tail(s) = evaluate(s.deferred_tail)     -- the tail is computed at selection time
```

The distinction is explicit in the book: with an ordinary list, both parts are evaluated when the
list is built; with a stream, the tail "is evaluated at selection time" (§3.5.1 Streams Are Delayed
Lists, `index_split_029:1119`–`:1121`). Delaying a value produces a "promise" to evaluate it later;
forcing performs that evaluation (`:1125`–`:1127`).

## The loop that needs delay

> In general, delay is crucial for using streams to model signal-processing systems that contain
> loops.
> — §3.5.4 Streams and Delayed Evaluation, `index_split_030:187`

A producer that consumes part of its own output must not build that part eagerly, or the loop never
starts (or never ends). The fix is to pass the recursive value as a *delayed* argument and force it
only when more than the first element is needed (§3.5.4, `index_split_030:237`–`:255`). The symptom
of getting this wrong is a pipeline that looks lazy but is strict at the recursive hop.

## Laziness unifies lists and streams

> With lazy evaluation, streams and lists can be identical, so there is no need for special forms or
> for separate list and stream operations.
> — §4.2.3 Streams as Lazy Lists, `index_split_034:479`

Under a lazy evaluator, a stream is just a list and the separate stream operations disappear; the
only further requirement is that the constructor of pairs not evaluate its second argument
(§4.2.3, `index_split_034:479`–`:481`). If a language's lists are strict, the stream type is what
restores the deferred tail.

## Memoization is a trap on an endless sequence

A delayed value that caches its first result is call-by-need, and that is usually what you want for a
value used many times. On a stream it is usually what you *don't* want: the cache retains every
element already produced, so an infinite stream memoized end to end grows without bound. Memoize the
*bounded* work (a page, a config lookup); leave the stream's tail uncached, or cap it.

## Decision rule — chains and streams

| Source | Shape | Force point |
|---|---|---|
| bounded and small | list | immediately, at the call |
| bounded and large | generator | the consumer's loop |
| unbounded or live | async generator with backpressure | one item per await |
| consumed more than once | materialise, or memoize the delayed object | once, at the first consumer |
| needs the whole thing before deciding (sort, aggregate) | list, explicitly | at the sort or aggregate |

Rule: **a chain is a delayed list — the head is known, the tail is a promise. Defer the tail; never
defer a step that must observe every item anyway.**

## Modern applications (not SICP)

- **Paginated and cursor APIs** — a page is a head, the next page is a promised tail; forcing pages
  one at a time is what keeps memory flat.
- **Generators and async iterators** — the native form of head plus promised tail; the body does not
  run until the first pull.
- **Streaming pipelines** — each hop yields per item; a single materialising step anywhere in the
  chain restores the eager cost the laziness was meant to avoid.
- **Event and signal sources** — modelled as sequences without mutable accumulators, exactly the
  §3.5 motivation.

**Boundary:** this reference keeps an endless sequence from materialising. How data flows between
systems, and what consistency a stream carries across them, is `data-intensive-design`; the
deferred-versus-eager decision itself is `lazy-vs-strict.md`.

## Receipts

| Claim | Section heading | EPUB member |
|---|---|---|
| a stream is a sequence; models state without assignment; represents huge/infinite sequences | §3.5 Streams | `index_split_029` :945, :953, :957 |
| list evaluates both parts at construction; a stream evaluates the tail at selection; the delayed value is a promise | §3.5.1 Streams Are Delayed Lists | `index_split_029` :1119–:1127 |
| loops require delay; the delayed argument is forced only when needed | §3.5.4 Streams and Delayed Evaluation | `index_split_030` :187, :237–:255 |
| under lazy evaluation lists and streams are identical | §4.2.3 Streams as Lazy Lists | `index_split_034` :479–:481 |
| memoizing a stream caches its elements | §3.5.1 | `index_split_029:1335` |
