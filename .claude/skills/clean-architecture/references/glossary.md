# Glossary

One line per term, plus the reference that owns its practical guidance. Terms the other files teach in
full are not repeated here; this is the index that tells you where the rule lives.

## Terms

| Term | In one line | Owned by |
|---|---|---|
| Actor | the group whose request is the reason a module changes; SRP is written in terms of actors (Ch. 7) | `solid.md` |
| Abstractness (`A`) | the fraction of a component's types that are interfaces or abstract classes (Ch. 14) | `dependency-rule.md` |
| Acyclic Dependencies Principle (ADP) | allow no cycles in the component dependency graph, or the components are released as one again (Ch. 14) | `dependency-rule.md` |
| Axis of change | the reason and rate at which a piece of code changes; where one exists, a boundary is justified (Ch. 17) | `boundaries.md` |
| Boundary | a crossing point that isolates and holds a likely change: neither side may know the other, and each can move alone (Ch. 17) | `boundaries.md` |
| Boundary crossing | at runtime only a call with data passing over it; the work is which side owns the data's shape and the interface (Ch. 18) | `boundaries.md` |
| Common Closure Principle (CCP) | gather into one component the classes that change at the same time for the same reason (Ch. 13) | `solid.md` |
| Common Reuse Principle (CRP) | don't force a user of a component to depend on classes it doesn't use — the generic form of the ISP (Ch. 13) | `solid.md` |
| Component | the unit of release and redeployment: one version number, one release record (Ch. 12) | `boundaries.md` |
| Critical Business Rule / Data | a rule that makes or saves money even when executed by hand, and the data it operates on (Ch. 20) | `entities-and-use-cases.md` |
| Decoupling mode | the level a boundary is enforced at: source, deployment or service (Ch. 16) | `boundaries.md` |
| Dependency Inversion Principle (DIP) | source dependencies refer to abstractions, not to volatile concretions, and the interface belongs to the consumer side (Ch. 11) | `solid.md` |
| Dependency Rule | source-code dependencies point only inward, toward higher-level policy (Ch. 22) | `dependency-rule.md` |
| Detail | anything that exists only so people and systems can talk to the policy: I/O, databases, web, servers, protocols, frameworks (Ch. 15) | `dependency-rule.md` |
| Distance (`D`) | how far a component sits from the main sequence (Ch. 14) | `dependency-rule.md` |
| Entity | critical business rules bound to their critical data behind an interface of functions; the least coupled thing in the system (Chs. 20, 22) | `entities-and-use-cases.md` |
| Humble object | making the hard-to-test side trivial so the testable side is pure (Ch. 23) | `boundaries.md` |
| Instability (`I`) | how much a component depends on others versus being depended upon (Ch. 14) | `dependency-rule.md` |
| Interface adapter | the circle that converts between inner shapes and an external agency: controllers, presenters, gateways, mappers (Ch. 22) | `entities-and-use-cases.md` |
| Interface Segregation Principle (ISP) | it is harmful to depend on a module that holds more than you need; split the interface by its clients (Ch. 10) | `solid.md` |
| Level | distance from the inputs and outputs; the basis for which way a dependency may point (Ch. 19) | `dependency-rule.md` |
| Liskov Substitution Principle (LSP) | an implementation must be substitutable for its contract, or the caller grows a special case (Ch. 9) | `solid.md` |
| Main | the outermost module that constructs everything and hands control to the policy; one per configuration (Ch. 26) | `boundaries.md` |
| Main sequence | the line where a component is as abstract as it is depended upon (Ch. 14) | `dependency-rule.md` |
| Open-Closed Principle (OCP) | a thing is extendable without being modified; achieved by separating what changes for different reasons and pointing dependencies inward (Ch. 8) | `solid.md` |
| Partial boundary | a change axis held open without full isolation: skip the last step, a one-dimensional interface, or a facade (Ch. 24) | `boundaries.md` |
| Plugin architecture | the outcome of the boundary discipline: anything optional or replaceable depends on the core, never the reverse (Ch. 17) | `boundaries.md` |
| Policy | the business rules and procedures; where the value of the system lives (Ch. 15) | `dependency-rule.md` |
| Request / Response model | the plain structures a use case accepts and returns: no framework ancestry, no entity references (Ch. 20) | `entities-and-use-cases.md` |
| Reuse/Release Equivalence Principle (REP) | the granule of reuse is the granule of release; Martin calls it weak advice (Ch. 13) | `solid.md` |
| Service | the strongest and most expensive boundary; a deployment choice, not evidence of decoupling (Ch. 27) | `boundaries.md` |
| Single Responsibility Principle (SRP) | a module is responsible to one actor; at component scale it is the CCP, at architectural scale the axis of change (Ch. 7) | `solid.md` |
| Stable Abstractions Principle (SAP) | a component should be as abstract as it is stable; with the SDP it is the DIP at component scale (Ch. 14) | `dependency-rule.md` |
| Stable Dependencies Principle (SDP) | depend in the direction of decreasing instability (Ch. 14) | `dependency-rule.md` |
| Use case | the application-specific rules describing how the automated system is used; it orchestrates entities and knows nothing of how data enters (Ch. 20) | `entities-and-use-cases.md` |
| Zone of pain | stable and concrete; only harmful when it is also volatile (Ch. 14) | `dependency-rule.md` |
| Zone of uselessness | abstract and undepended-on — a dead abstraction (Ch. 14) | `dependency-rule.md` |

## Which File Owns What

| File | Owns |
|---|---|
| `dependency-rule.md` | the rule, policy vs detail, level, the arrow tests, component metrics |
| `solid.md` | the five symptoms, component cohesion and coupling, ISP and release |
| `entities-and-use-cases.md` | business rules, entity vs use case, what may cross an inner line |
| `boundaries.md` | what a boundary is for, its forms and cost, decoupling modes, interface width and ownership |
| `cheatsheet.md` | the same decisions as one-page lookup tables |
| `glossary.md` | this index |
