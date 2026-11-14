# Boundaries Hold a Change

The Dependency Rule fixes which way an arrow may point. It does not say where to put one. Inversion is
only the **mechanism** — polymorphism lets any source dependency be turned around by inserting an
interface between the two modules (Ch. 5). The **justification** is a different thing: a boundary is a
crossing point that isolates and holds a *likely change*, and it earns its keep only where one exists
(Ch. 17).

> Boundaries are drawn where there is an axis of change. The components on one side of the boundary
> change at different rates, and for different reasons, than the components on the other side.
> — Ch. 17

What a boundary buys shows up in the failure it prevents: arranged as plugins, the system gets
*firewalls across which changes cannot propagate* (Ch. 17). The business rules cannot be hurt by a
change to the GUI; the GUI cannot be hurt by a change to the database; neither needs the other to
exist. Because the arrows are what carry change, the boundary is the arrow set — not a layer, a
folder, or a diagram.

## Inversion Alone Holds Nothing

- **"We inverted the dependency" is not a finding.** If the two sides always change together, an
  interface between them is upkeep with nothing to buy. The test is a named axis of change, not the
  shape of the diagram.
- **Inversion is also what lets you defer a decision** — which database, which web framework, whether
  there is a service at all (Chs. 15, 17) — and deferral is worth something only while the decision is
  one you have not been forced to make yet.
- **Every partial form decays.** A full boundary is expensive, so the cheaper placeholders below are
  usually the right starting point; they hold only while the interfaces stay reciprocal. Without
  them, *nothing prevents this kind of backchannel other than the diligence and discipline of the
  developers and architects* (Ch. 24). An interface kept "just in case" is the one that rots.
- **The cost question is asked continuously, not once.** You do not decide at the start which
  boundaries to implement; you watch as the system evolves, and implement them *right at the
  inflection point where the cost of implementing becomes less than the cost of ignoring* (Ch. 25).

The operative sentence is not "there is a dependency to invert" but "these two things change for
different reasons, and each side must be able to move without the other". SRP is what locates the
line; the boundary is where you spend money on it (Chs. 7, 17).

## The Change-Axis Test

Run this before drawing anything. A row answered in the middle column is a reason to keep deciding,
not yet a reason to build.

| Ask | A boundary is justified | Not yet |
|---|---|---|
| Can you name the reason each side changes, in one clause each? | that pair is the change axis SRP uses to place the line | you have a hypothesis; wait for the second reason to appear |
| Do they also change at different *rates*? | a full boundary earns its continuing cost | take a partial form, or none |
| Does one side's change force the other to be rebuilt, retested or redeployed today? | that measured cost is what the boundary removes | the boundary is speculative |
| Are you deferring a decision you are not yet forced to make? | the boundary is buying options (Ch. 15) | defer by shape, not by interface count |
| Will the crossing be chatty, or synchronous on a hot path? | keep it in the same address space and use the weakest form that holds the change | a stronger form is affordable |
| Would the two sides still be independent if no one were watching? | the interface is doing the work | it is a convention; either enforce it or drop it |

Two rows answered "no" is the common case, and the answer is: extract a function, not an interface.

## Small Interfaces, Owned by the Client

Two rules cut an interface down to the size it should be.

- **The client owns it.** *The API is defined and owned by the user, rather than by the implementer*
  (Ch. 25): the inner circle declares what it needs, the outer circle implements it. An interface
  written to describe an implementation's full surface is owned by the wrong side.
- **It carries only what its client calls.** Depending on a module that holds more than you need is
  harmful: a change to an operation you never call still forces you to recompile, revalidate and
  redeploy, which is exactly the framework-bound-to-a-database case in the ISP's architectural
  example (Ch. 10) and the CRP's restatement, *don't depend on things you don't need* (Ch. 13).

Width is cheap; forced movement is not. The cost is not the number of interfaces — it is a client
made to revalidate, redeploy or re-release for something it never calls.

| Situation | Interface to write |
|---|---|
| one caller, one implementation | one interface owned by the caller, carrying only the operations that caller calls |
| several callers with different needs | one interface per client group; sharing puts them on each other's release schedule |
| caller and implementation changed and released together by one team | no interface yet — the split waits until they part |
| an interface wider than every client's needs | split it; the unused width is a standing recompilation and redeployment cost |
| a boundary whose axis of change never appeared | delete it and keep the plain call |

Release cadence is the other half of the argument, and it is a *component* question rather than a
per-class one (Chs. 13, 14): the granule of reuse is the granule of release, so things released
together carry one version number and one release record and consumers can decide when to adopt a
change (REP); gather what changes together so only one component has to be redeployed (CCP); release
components with release numbers so no team is at the mercy of another's build (ADP). Two honesty
notes from the book itself: Martin calls REP *weak advice* and says its violations are detected by the
people downstream, so lean on CCP and CRP; and ADP exists because a cycle re-merges components, after
which they are released as one again whatever the folder tree says. `solid.md` carries the three
cohesion principles with their tension.

## What a Boundary Costs, and the Cheapest Form That Holds It

A full boundary needs reciprocal interfaces, input/output data structures, and the machinery to
compile, test and deploy the two sides independently (Ch. 24). That is continuing cost, so pick the
cheapest form that still holds the change.

| Form | What it holds | What still leaks | Choose when |
|---|---|---|---|
| Full boundary (reciprocal interfaces, independent compile and deploy) | either side can be changed and released alone | nothing structural; only the discipline of what crosses | the axis of change is proven and the release cadences differ |
| Skip the last step (all interfaces in place, deployed as one unit) | the future split | the separation weakens if the split never happens | you want the option without the release machinery |
| One-dimensional (a single client-owned interface, implemented by the service side) | the client from implementation churn | backchannels, because there is no reciprocal interface to stop them | one genuine plugin point with one consumer |
| Facade | nothing structural — it is a convention | everything: the client keeps a transitive dependency on all of it, and a compiled client rebuilds when anything behind it changes | you want a narrower reading surface, not isolation |
| No boundary | — | everything | both sides change for the same reason, at the same time |

Boundary strength rises with the physical distance the crossing has to travel (Ch. 18). The stronger
the boundary, the fewer, coarser and less chatty the crossings must be:

| Physical form | What a crossing costs | Chattiness you can afford |
|---|---|---|
| source-level split in one process | a function call; data defined on the called side | very high |
| independently deployable unit | dynamic linking at load or start | high |
| separate local process | marshalling, context switches | limited |
| separate service over a network | packets; tens of milliseconds to seconds | low — design the crossing for latency |

The mode is itself a decision to keep open (Ch. 16):

| Mode | What enforces it | Reversing it later |
|---|---|---|
| source | what a module may import | free |
| deployment (a library, archive or package unit) | separate deployable units | cheap |
| service | the network between the two | expensive — and it does not remove coupling, it moves it onto the network (Ch. 27) |

The recommendation is explicit: push the decoupling to the point where a service *could* be formed,
then leave the components in the same address space as long as possible (Ch. 16), so a system can be
born as one process, grow into deployable units, and slide back down when operations get simpler.
Decoupling at the service level by default pays the network cost in development time and buys nothing
at runtime.

## Two Boundary Decisions That Are Not Interface Questions

- **Organization is not encapsulation** (Ch. 34, *Organization versus Encapsulation*). A folder tree
  enforces nothing by itself: if nothing can be hidden, layers, slices and component directories all
  compile to the identical program, and no style is being enforced. Make the rule mechanical — use the
  language's access control so the forbidden arrow cannot compile, and split source trees where the
  language cannot express it, budgeting that maintenance knowingly.
- **The module that constructs everything sits outermost, and nothing depends on it** — the one place
  where concrete dependencies are expected to remain, one per configuration (Ch. 26). How that module
  receives what it constructs is the subject of the `dependency-injection` skill; the direction claim
  is all this file makes.
- **A service is a boundary mode, not a virtue** (Ch. 27). It buys independent deployment; it does not
  buy decoupling. A service that must change whenever another service changes is not a boundary.

## Verification

- For each boundary you drew, you can state both change reasons out loud, one clause each.
- Every interface is owned by the side that calls it, and carries only operations that side calls.
- The two sides can be built and released independently *today*, or the form you chose is recorded as
  a deliberate partial one with that risk named.
- A boundary whose axis never appeared has been deleted rather than kept "for later".
- No crossing carries an entity, a persistence row or a framework structure (see
  `entities-and-use-cases.md`).

## See Also

- `dependency-rule.md` — the arrow rules every boundary has to keep true, and the level ordering.
- `solid.md` — ISP/CRP and the component cohesion principles this file leans on.
- `entities-and-use-cases.md` — the innermost side of a boundary, and what may cross it.
- `cheatsheet.md` — these decisions as lookup tables.
- `glossary.md` — the terms used here, each pointing at its owner.
