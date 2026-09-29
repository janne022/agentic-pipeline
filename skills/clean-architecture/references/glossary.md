# Glossary

One line per term, plus the reference that owns it. Chapters are the book's.

## Terms

| Term | In one line | Owned by |
|---|---|---|
| Actor | the group (one or more people) whose request is the reason a module changes; SRP is written in terms of actors | `references/solid.md` |
| Abstractness (`A`) | `Na / Nc` — the fraction of a component's classes that are interfaces or abstract classes (Ch. 14) | `references/dependency-rule.md` |
| Acyclic Dependencies Principle (ADP) | allow no cycles in the component dependency graph (Ch. 14) | `references/dependency-rule.md` |
| Axis of change | the reason-and-rate at which a piece of code changes; where an axis exists, a boundary is justified (Ch. 17) | `references/boundaries.md` |
| Boundary | a line that holds a change: neither side may know the other, and each can change independently | `references/boundaries.md` |
| Boundary crossing | at runtime, just a call with data; the work is in which side owns the data's definition and the interface (Ch. 18) | `references/boundaries.md` |
| Common Closure Principle (CCP) | gather into one component the classes that change at the same time for the same reason — SRP at component scale (Ch. 13) | `references/solid.md` |
| Common Reuse Principle (CRP) | don't force users of a component to depend on classes they don't use — ISP at component scale (Ch. 13) | `references/solid.md` |
| Component | the unit of deployment and release; the thing that carries a version (Ch. 12) | `references/boundaries.md` |
| Critical Business Data | the data a critical rule operates on, which would exist without the system (Ch. 20) | `references/entities-and-use-cases.md` |
| Critical Business Rule | a rule that makes or saves money even if executed by hand (Ch. 20) | `references/entities-and-use-cases.md` |
| Decoupling mode | the level a boundary is enforced at: source, deployment, or service (Ch. 16) | `references/boundaries.md` |
| Dependency Inversion Principle (DIP) | source dependencies refer to abstractions, not to volatile concretions; the interface belongs to the consumer (Ch. 11) | `references/solid.md` |
| Dependency Rule | source-code dependencies point only inward, toward higher-level policy (Ch. 22) | `references/dependency-rule.md` |
| Detail | everything that does not affect the behaviour of the policy: I/O, databases, web, protocols, frameworks (Ch. 15) | `references/dependency-rule.md` |
| Distance (`D`) | `abs(A + I - 1)` — how far a component sits from the main sequence (Ch. 14) | `references/dependency-rule.md` |
| Entity | critical business rules bound to their critical data; the most stable, most abstract thing in the system (Chs. 20/22) | `references/entities-and-use-cases.md` |
| Frameworks and drivers | the outermost circle: glue to the tools; the web, the database and the framework all live here (Ch. 22) | `references/boundaries.md` |
| Humble object | the pattern of making the hard-to-test side trivial so the testable side is pure (Ch. 23) | `references/boundaries.md` |
| Instability (`I`) | `fan-out / (fan-in + fan-out)`; 0 = nothing depends outward, 1 = nothing depends on it (Ch. 14) | `references/dependency-rule.md` |
| Interface adapter | the circle that converts between the inner shapes and an external agency: controllers, presenters, gateways, mappers (Ch. 22) | `references/entities-and-use-cases.md` |
| Interface Segregation Principle (ISP) | don't depend on more than you need; split the interface by its clients (Ch. 10) | `references/solid.md` |
| Level | distance from the inputs and outputs; the basis for which way a dependency may point (Ch. 19) | `references/dependency-rule.md` |
| Liskov Substitution Principle (LSP) | an implementation must be substitutable for its contract, or the caller grows a special case (Ch. 9) | `references/solid.md` |
| Main (component) | the outermost, dirtiest component that constructs everything and hands control to the policy; one per configuration (Ch. 26) | `references/boundaries.md` |
| Main sequence | the line from `(1, 0)` to `(0, 1)` on the I/A graph: be abstract in proportion to being depended upon (Ch. 14) | `references/dependency-rule.md` |
| Open-Closed Principle (OCP) | a thing should be extendable without being modified; achieved by separating on change axes and pointing dependencies inward (Ch. 8) | `references/solid.md` |
| Partial boundary | a boundary held open without full isolation: skip the last step, a one-dimensional interface, or a facade (Ch. 24) | `references/boundaries.md` |
| Plugin architecture | the outcome of the boundary discipline: everything optional or replaceable depends on the core, never the reverse (Ch. 17) | `references/boundaries.md` |
| Policy | the business rules and procedures; where the system's value lives (Ch. 15) | `references/dependency-rule.md` |
| Request / Response model | the plain structures a use case accepts and returns; no framework ancestry, no entity references (Ch. 20) | `references/entities-and-use-cases.md` |
| Reuse/Release Equivalence Principle (REP) | the granule of reuse is the granule of release (Ch. 13) | `references/solid.md` |
| Service | the strongest and most expensive boundary; a deployment choice, not evidence of decoupling (Ch. 27) | `references/boundaries.md` |
| Single Responsibility Principle (SRP) | a module is responsible to one actor; restated for components as CCP and for the architecture as the axis of change (Ch. 7) | `references/solid.md` |
| Stable Abstractions Principle (SAP) | a component should be as abstract as it is stable; with SDP it is DIP at component scale (Ch. 14) | `references/dependency-rule.md` |
| Stable Dependencies Principle (SDP) | depend in the direction of decreasing instability (Ch. 14) | `references/dependency-rule.md` |
| Use case | the application-specific rules describing how the automated system is used: input, output, processing steps (Ch. 20) | `references/entities-and-use-cases.md` |
| Zone of pain | `(0, 0)`: stable and concrete — rigid; only harmful if it is also volatile (Ch. 14) | `references/dependency-rule.md` |
| Zone of uselessness | `(1, 1)`: abstract and undepended-on — dead abstraction (Ch. 14) | `references/dependency-rule.md` |
