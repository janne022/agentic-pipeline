# Boundaries

Software architecture, in this book's words, is *the art of drawing lines* (Ch. 17). The lines
exist for one purpose: **to hold a change** so it cannot propagate across them, and to keep
decisions that are not yet forced from polluting the core.

## What a Boundary Is For

> Boundaries are drawn where there is an axis of change. The components on one side of the
> boundary change at different rates, and for different reasons, than the components on the
> other side. — Ch. 17

Two consequences that decide most cases:

- **A boundary that only inverts a dependency is ceremony.** Reciprocal interfaces around
  code that always changes together add upkeep and protect nothing. The justification is a
  named axis of change, not the shape of the diagram.
- **The purpose is deferral.** The goal of the architect is to minimise the human effort of
  building and maintaining the system, and the thing that consumes it is coupling to
  *premature decisions* (Ch. 17). "A good architect maximises the number of decisions not
  made" (Ch. 15).

Draw the line between things that matter and things that do not: business rules ↔ database,
business rules ↔ GUI, GUI ↔ database (Ch. 17). The result is a plugin structure in which the
core is immune to the plugins — the asymmetry JetBrains and Microsoft have, where one side's
changes cannot hurt the other (Ch. 17).

| Decision that can be deferred | Deferred until |
|---|---|
| which database, or whether one at all | the rules are written and tested |
| which web framework, or whether the web | the policy works without an interface |
| REST, message bus, service split | the deployment actually needs isolation |
| how dependencies are supplied to the code | the point where construction is unavoidable |

## What Crosses, and What It Costs

A full boundary needs reciprocal interfaces, input/output structures, and the machinery to
compile and deploy the two sides independently (Ch. 24). That is real, continuing cost — so
pick the cheapest form that still holds the change.

| Form | What it protects | What can still leak | Choose when |
|---|---|---|---|
| Full boundary (reciprocal interfaces, independent compile + deploy) | both directions: either side can be changed and released alone | nothing architectural; only discipline about crossing data | the axis of change is proven, and the two sides have different release cadences |
| Skip the last step (all the interfaces in place, deployed as one unit) | the future split | nothing today; the separation weakens if the split never happens (FitNesse, Ch. 24) | you want the option without the release management |
| One-dimensional (a single interface used by the client, implemented by the impl — the Strategy shape) | the client from implementation churn | backchannels, because there is no reciprocal interface to stop them | a genuine plugin point with a single consumer |
| Facade | nothing structurally; it is a convention | everything — the client keeps a transitive dependency on every class behind it, and in a compiled language a change behind it forces the client to rebuild | you only need a narrower reading surface, not isolation |
| No boundary | — | everything | the two sides change for the same reason at the same time |

Boundary strength follows how much machinery the crossing must pass through (Ch. 18). The
stronger the boundary the fewer, coarser and less chatty the crossings must be:

| Physical form | Crossings | Chattiness affordable |
|---|---|---|
| source-level split in one process (monolith) | plain function calls, data defined on the called side | very high |
| deployment unit (jar, DLL, gem) | function calls, dynamic linking once | high |
| local process | OS calls, marshalling, context switches | limited |
| service (network) | packets, tens of ms to seconds | low — design for latency |

## Which Decoupling Mode

The same logical boundary can be enforced at three levels (Ch. 16), and the mode is itself an
option to keep open:

| Mode | Enforced by | Reversible? |
|---|---|---|
| source level | what a module may import; one address space | trivially |
| deployment level | separate deployable units | cheaply |
| service level | network only; independent source and binaries | expensively |

The recommendation is explicit (Ch. 16): **push the decoupling to the point where a service
could be formed, then leave the components in the same address space as long as possible.** A
good architecture lets a system be born a monolith, grow into deployable units, and slide
back again if operations get simpler. Decoupling at the service level by default is expensive
in development time and encourages coarse-grained separation that is never fine-grained enough.

Duplication is the trap that closes this option. Two use cases with similar screens, similar
algorithms or similar queries are usually *accidental* duplicates: if they change at different
rates for different reasons, unifying them is the error, and separating them later is the
cost. A view model that mirrors a database row is not duplication either — it is the boundary
being paid for, in one small file (Ch. 16).

## Enforcement Beats Convention

- **Organization is not encapsulation** (Ch. 34). If every type is exported, packages are
  folders: horizontal layers, vertical slices, ports and adapters and components all compile
  to the identical program, and no style is being enforced. Use the language's access control
  (module-private, non-exported, package-internal) so the *compiler* rejects the forbidden
  arrow, rather than a review, a static-analysis rule, or "we trust our developers".
- Split source trees when the compiler cannot express the rule, and accept that as a real
  maintenance cost (Ch. 34).
- Keep the entry point outermost and dirty. The component that constructs everything lives in
  the outermost circle, nothing depends on it, and there is one per configuration (dev, test,
  production, per customer) — that is the one place where concrete dependencies are expected
  to remain (Ch. 26).
- Treat tests as part of the system, with their own boundary (Ch. 28), and keep the
  hard-to-test part thin and dumb behind a humble object (Ch. 23): the presenter formats, the
  view does nothing; the gateway translates, the rules do not.

## Services Are a Boundary Mode, Not a Virtue

A service is the strongest boundary and the most expensive one (Ch. 27). What it buys is
independent deployment; what it does not buy is decoupling — cross-cutting concerns and
changes that span several services still couple them, and a service that must be changed
whenever another one changes is not a boundary at all. Decide it as a deployment question, by
the mode table above, not as a statement about architecture quality.
