# SOLID as One Dependency-Direction Discipline

The five letters are usually taught as five rules. Read them instead as **one discipline seen from
five sides**: every dependency points at something stable and abstract enough to be depended on, and
every module has exactly one axis of change. That is the same statement as the Dependency Rule in
`dependency-rule.md`, applied one class at a time — and the bridge is explicit in the book: at the
architectural level SRP becomes *the* axis of change that creates boundaries (Ch. 7).

Each letter is a **symptom you can see in the code**. Behind each symptom is one of exactly two
defects: an arrow pointing the wrong way, or two independent reasons to change fused into one
module. Use the table as a diagnosis list, never as a definitions list.

*Honesty note.* The book frames SRP explicitly as "looking at the symptoms of violating it" (Ch. 7,
where the two symptoms are named). Treating all five letters as one symptom set is this skill's
synthesis — the other four are stated as principles with architectural consequences. Every row is
anchored to the chapter that states it, so the claim is checkable.

| Letter | Symptom you can see | Defect behind it | First move | Source |
|---|---|---|---|---|
| **SRP** | two people want two different changes in one file; a "shared" helper whose edit breaks one of them | two change sources coupled through one module | split by the actor who asks for the change; share plain data, not behaviour | Ch. 7 |
| **OCP** | a new variant forces edits *inside* the thing that was supposed to be closed (a printed report added beside a web report) | the detail sits inside or above the policy, so extension requires modification | put an interface on the protected side; the variant implements it | Ch. 8 |
| **LSP** | a caller needs `if isinstance(x, SpecialCase)` because one implementation quietly violates its contract (the taxi service that abbreviated `destination` to `dest`) | an implementation that is not substitutable — a dependency on one concrete detail | make the interface's *semantics* the contract; move the variance into data | Ch. 9 |
| **ISP** | a client is recompiled, revalidated or redeployed for an operation it never calls; an imported module drags baggage (framework `F` bound to database `D`) | the interface is wider than the client's axis of change | split the interface per client; depend only on what you call | Ch. 10 |
| **DIP** | an import of a volatile concretion inside a high-level module | the arrow points at the volatile thing | declare the interface on the *using* side; the volatile module implements it | Ch. 11 |

## SRP Is One Sentence at Three Scales

"A module should be responsible to one, and only one, actor" (Ch. 7) — where an actor is the group of
people who ask for a change.

| Scale | Statement | Failure it prevents |
|---|---|---|
| Source file / class | one file serves one actor | CFO, COO and CTO sign-offs collapsing into one file: the shared `regularHours()` edit that silently corrupts another department's report |
| Component (CCP, Ch. 13) | gather what changes together, for the same reason, at the same time | one change forcing a release across several components |
| Architecture (Ch. 17) | boundaries are drawn on the axis of change | a boundary that inverts dependencies but holds nothing |

The test is the same in all three rows: name the reason for the change, then name the *other* reason
living in the same module. If you cannot name a second one, you cannot justify the split.

## Component Cohesion: The Same Idea in Tension

Three principles decide what belongs in one component (Ch. 13) and they pull in opposite directions.
The balance moves over a project's life, so this is a position to choose, not a rule to satisfy.

| Principle | Rule | Push |
|---|---|---|
| **REP** — Reuse/Release Equivalence | the granule of reuse is the granule of release: one version number, one release record, one changelog | components get **bigger** |
| **CCP** — Common Closure | gather what changes at the same time for the same reason | components get **bigger** |
| **CRP** — Common Reuse | do not force a user of a component to depend on classes it does not use | components get **smaller** |

Early on, develop-ability matters more than reuse, so CCP dominates; later, REP starts to dominate.
Martin calls REP **"weak advice"** himself — "should make sense" is hand-waving — while insisting
violations are easy to detect: if you violate it, your users notice. Lean on CCP and CRP; treat REP as
a tie-breaker.

## ISP Is About Forced Movement, Not Interface Size

The ISP's own chapter says it is nearly invisible in a dynamically typed language, because no
declarations means no forced recompilation (Ch. 10). The claim that survives the language choice is:
**it is harmful to depend on a module that contains more than you need.** Depending on a component
means depending on everything in it, so a change in a part you never use still forces you to
revalidate and redeploy. That is the component-scale version of the same idea, the CRP, which the
book calls "the generic version of the ISP" (Ch. 13).

Decisions that follow:

- Prefer several small interfaces, each owned by its caller, over one wide interface owned by an
  implementation. The number of interfaces is not the cost; the number of *forced* redeployments is.
- Importing a library imports its dependencies: if it is bound to something you would not have
  chosen, its unrelated parts can still force you to move.
- "We all deploy together" is the same defect deferred to the day the first component ships
  separately.

## Where Concretions Are Allowed

DIP violations cannot be removed entirely and should not be chased (Ch. 11): something has to
construct concrete things, and the standard library and OS are concrete and stable. Collect what
remains into a small number of outer modules, one per configuration, so the violation is contained
where you expect it. How those modules get what they construct belongs to the `dependency-injection`
skill; the direction is the subject here. The folder-scale realisation in Python web code is
`vertical-slice-architecture` — this file is the *why* behind that shape, not a second copy of it.

## Reviewer's Questions

| Ask | Letter it tests |
|---|---|
| Who asked for this change, and is a second actor's request answered in the same file? | SRP |
| If a third variant appears tomorrow, which already-existing files must I edit? | OCP |
| Does any caller need to know which implementation it is holding? | LSP |
| Does anything depend on an operation, field or package it does not use? | ISP |
| Is this import concrete *and* volatile? | DIP |
| Are these two things changed together but released apart, or released together but changed apart? | REP / CCP / CRP |

## See Also

- `dependency-rule.md` — the same rule stated for the whole graph, with arrow tests.
- `boundaries.md` — what to do with the axis of change once SRP has located it.
- `cheatsheet.md` — the five symptoms as a one-page diagnostic table.
- `glossary.md` — the terms this file uses, with their owners.
