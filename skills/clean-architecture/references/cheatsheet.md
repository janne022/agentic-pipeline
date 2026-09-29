# Cheatsheet

Decision tables, in the order a design question usually arrives.

## 1. Policy or Detail?

| Question | Policy | Detail |
|---|---|---|
| Would the business state this rule without a computer? | yes | no |
| Does it name a vendor, product, protocol, driver or file format? | no | yes |
| Would it change because a library or platform released something? | no | yes |
| Does it decide *when* and *in what order* the rules run for this application? | no — that is a use case rule | the transport and storage underneath it are details |
| If the whole system were rewritten tomorrow, would this survive? | yes | no |

Policy goes inward and is named in domain words. Detail goes outward, behind an interface its
consumer owns.

## 2. Which Circle?

| Thing | Circle | May depend on |
|---|---|---|
| Critical business rules and their data (entities) | innermost | nothing |
| Application rules that sequence the entities (use cases) | inner | entities, interfaces it owns |
| Presenters, views, controllers, gateways, mappers | adapters | use cases and its own framework |
| Database, web server, messaging, drivers, vendor SDKs | outermost | anything inward |
| The entry point that constructs everything | outermost, dirtiest | all of it, and nothing depends on it |

## 3. Is This Arrow a Violation?

| Arrow | Verdict | Fix |
|---|---|---|
| outer names inner | correct | — |
| inner names outer | violation | declare the interface on the inner side, implement it on the outer side |
| inner names an outer *data format* (a row, a generated DTO, a request object) | violation | define the crossing data in the inner circle, in the inner circle's shape |
| two peers import each other | cycle | invert one edge, or extract the shared classes into a third module both depend on |
| a stable module depends on a volatile one | SDP violation | invert it, or move the volatile thing behind an interface the stable module owns |
| a highly depended-on module is concrete | `A≈0, I≈0` — zone of pain | extract the abstraction its dependents need |

## 4. Where Does the Boundary Go — and Do I Need One?

| Test | If yes | If no |
|---|---|---|
| Do the two sides change at different rates, for different reasons? | a boundary is justified | no boundary; extract a function, not an interface |
| Can you name the two reasons in one clause each? | proceed | you have a hypothesis, not an axis of change — wait for the second reason |
| Does one side's change force the other's redeploy today? | measure it; that cost is what the boundary removes | the boundary is speculative |
| Is the crossing going to be chatty or high-latency? | pick a weaker, in-process form | a stronger form is affordable |
| Are you deferring a decision (database, web, bus) you have not been forced to make? | the boundary is earning its keep | defer by shape, not by interface count |

SRP tells you where the line goes: it is drawn on the axis of change, not on the diagram's
symmetry.

## 5. Which Boundary Form?

| Situation | Form |
|---|---|
| Proven axis of change, different release cadences | full boundary; independent compile and deploy |
| Want the option, not the release management | everything in place, deployed as one unit ("skip the last step") |
| One consumer, one plugin point | a single interface, client-side ownership |
| Only need a narrower reading surface | a facade, and accept the transitive dependency |
| Same reason to change | no boundary |

## 6. Which Decoupling Mode?

| Situation | Mode | Reversible cost |
|---|---|---|
| One team, one deploy, unclear future | source level, one address space | none |
| Several teams must release independently | deployment units | low |
| Operations demand isolation the process cannot give | service | high — and it does not remove coupling, it moves it onto the network |

Default: decouple to the point where a service *could* be formed, then keep the components in
the same address space for as long as possible.

## 7. Smell → Principle → First Move

| Smell | Principle | First move |
|---|---|---|
| two actors' changes colliding in one file | SRP | split by the actor who asked; share plain data only |
| adding a variant edits the thing that was meant to be closed | OCP | interface on the protected side; the variant implements it |
| caller branches on the implementation's type | LSP | make the contract's semantics explicit; move variance into data |
| a client redeployed for an operation it never calls | ISP/CRP | split the interface per caller |
| a domain module importing a driver or a vendor SDK | DIP | interface owned by the domain module |
| change must be released across several modules | CCP | gather what changes together |
| a release forces revalidation of things that did not change | CRP | don't depend on things you don't need |
| a cycle in the imports | ADP | invert one edge, or extract a shared module |
| an interface this service is the only implementer of | zone of uselessness | delete it, or find the missing consumer |

## 8. What to Expect When It Is Right

| Expectation | Because |
|---|---|
| the cost of a change tracks its **scope**, not the shape of the system (Ch. 2) | the architecture is shape-agnostic, so a request cannot arrive as the wrong-shaped puzzle piece |
| a use case test starts no infrastructure | the policy has no dependency on its details |
| the codebase's top level names the use cases, not the framework | the shape screams the intent (Ch. 21/16) |
| replacing a database, web layer or vendor is a change in one adapter | everything outward plugs into the policy |
| the design is not more expensive — it is cheaper per change (Ch. 1/2) | the discipline is spent once, in the direction of the arrows |

If those do not hold, the arrows are wrong somewhere; re-read the arrow set before adding
mechanism.
