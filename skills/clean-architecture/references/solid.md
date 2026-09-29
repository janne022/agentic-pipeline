# SOLID as One Principle

The five letters are usually taught as five rules. They are one principle seen from five
sides: **every dependency must point at something stable and abstract enough to be depended
on, and every module must have exactly one axis of change.** Each letter names a symptom you
can see in the code; behind each symptom is the same defect — an arrow pointing the wrong way,
or two change axes fused into one module.

Read the table as a diagnosis list, not as definitions.

| Letter | Symptom you can see | The dependency defect behind it | First move |
|---|---|---|---|
| **SRP** | one file whose two halves are wanted by two different people; a "shared" helper called from both, whose edit breaks one of them | two independent change sources coupled through one module | split by the actor who asks for the change; share the plain data, not the behaviour |
| **OCP** | a new variant of a thing forces edits inside the thing that was supposed to be closed (Ch. 8: web report + print report) | the detail sits inside or above the policy, so extension is impossible without modification | put an interface on the protected side; the variant implements it |
| **LSP** | a caller needs `if isinstance(x, SpecialCase)` (Ch. 9: a taxi service that abbreviates `destination` to `dest`) | an implementation that is not substitutable for its contract — i.e. a dependency on one concrete detail | make the interface's *semantics* the contract, and move the variance into data/configuration, not branches |
| **ISP** | a client is recompiled, revalidated or redeployed for an operation it never calls; an imported module carries baggage (Ch. 10: framework `F` bound to database `D`) | the interface is wider than the client's change axis | split the interface per client; depend only on what you call |
| **DIP** | `import` of a volatile concretion inside a high-level module | the arrow points at the volatile thing | declare the interface on the *using* side and let the volatile module implement it |

## SRP Is Three Principles Wearing One Name

SRP is *"a module should be responsible to one, and only one, actor"* (Ch. 7). It reappears
at every scale, and the same sentence decides the architecture at the top of the ladder:

| Level | Statement | Failure it prevents |
|---|---|---|
| Source file / class | a module serves one actor | two teams (CFO/COO/CTO) editing one file; the "careful, we share `regularHours()`" bug |
| Component (CCP, Ch. 13) | gather classes that change at the same time and for the same reason | a change that must be released across several components |
| Architecture (Ch. 17) | **boundaries are drawn on axes of change** | a boundary that inverts dependencies but holds no change |

"One reason to change" is the test in all three rows: name the reason, then name the *other*
reason living in the same module. If you cannot name a second one, you cannot justify the split.

## Component Cohesion: the Same Idea, in Tension

Three principles decide what goes in one component together (Ch. 13). They pull against each
other, and the balance moves over a project's life.

| Principle | Rule | Direction of push |
|---|---|---|
| **REP** — Reuse/Release Equivalence | the granule of reuse is the granule of release: things released together live together, with one version and one changelog | components get *bigger* |
| **CCP** — Common Closure | gather what changes at the same time for the same reason | components get *bigger* |
| **CRP** — Common Reuse | don't force a user of a component to depend on classes it does not use | components get *smaller* |

Early in a project develop-ability matters more than reuse, so CCP dominates. As the system
becomes something others draw from, REP starts to dominate. Over-focusing on REP+CCP
produces too many impacted components per change; over-focusing on CCP+REP produces releases
nobody needed. This is a tension to be positioned, not a rule to be satisfied.

## ISP Is About Release Cadence

The ISP's own chapter admits it is nearly invisible in a dynamic language: no declarations,
therefore no forced recompilation (Ch. 10). Its deeper claim survives language choice —
**it is harmful to depend on a module that contains more than you need.** The component-scale
version is the CRP: depending on a component means depending on everything in it, so a
change there means revalidating and redeploying you, whether or not the change concerned you.

Practical consequences:

- Prefer several small interfaces owned by their callers over one wide interface owned by an
  implementation. The number of interfaces is not a cost; the number of *forced redeploys* is.
- Importing a library drags in its dependencies: if `F` is bound to `D`, then a change in a
  part of `D` that `F` never uses can still force you to move.
- "Everything is fine because we all deploy together" is the same defect deferred to the day
  the first component ships separately.

The `vertical-slice-architecture` skill applies this at folder scale: a slice's public
surface is its router, and everything else in the slice is implementation nobody outside it
may import.

## Where the Details Are Allowed to Be Concrete

DIP violations cannot be removed entirely, and should not be chased (Ch. 11): the system must
construct concrete things somewhere, and the operating system and standard library are
concrete and stable. The rule is to **collect the remaining concrete dependencies into a
small number of concrete modules** — typically one outermost module per configuration — so
that the violation is contained in a place you expect to be dirty. Cross-reference
`dependency-injection` for how those modules receive what they construct.

## Reviewer's Questions

| Ask | Letter it tests |
|---|---|
| Who asked for this change, and is there a second answer to that question in the same file? | SRP |
| If I add a third variant tomorrow, which existing files must I edit? | OCP |
| Does any caller need to know which implementation it holds? | LSP |
| Does any module depend on an operation, field or package it does not use? | ISP |
| Is this import concrete *and* volatile? | DIP |
| Are these two things released together but changed separately, or changed together but released separately? | REP/CCP/CRP |
