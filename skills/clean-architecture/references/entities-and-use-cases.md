# Entities and Use Cases

The domain core is not a data model. It is **behaviour and rules**, and it is the least coupled thing
in the system: nothing in it may name anything outside it, and everything outside it may depend on it
(Chs. 20, 22). This is the innermost module that `dependency-rule.md` is protecting.

## Two Kinds of Business Rule

Business rules are what make or save the business money — and the critical ones do so whether or not a
computer is involved (Ch. 20).

| | Critical Business Rule | Application-specific rule |
|---|---|---|
| Test | the rule would make or save money even if it were executed manually — calculated by a clerk, or with an abacus | the rule makes sense only inside the automated system |
| Example (Ch. 20) | the bank charges N% interest on a loan | do not offer a payment estimate until contact information is validated and the candidate's credit score clears the cutoff |
| Lives in | an **Entity**, bound to its Critical Business Data | a **Use Case** |
| Knows about | nothing outside itself | the Entities it drives |
| Change driver | the business itself | how this application operates |

An **Entity** binds a small set of critical business rules to the data they operate on, and its
interface is precisely the functions that implement those rules (Ch. 20). It stands alone as a
representative of the business, "pure business and nothing else": unsullied by database, UI or
framework concerns. It does not have to be a class — a module of functions and data satisfies the
rule, as long as the rules and their data live together in one separate unit. If the same rule would
apply in a manual process, it is entity material.

A **Use Case** is a description of how the automated system is used: the input provided, the output
returned, and the processing steps that produce it. It holds the rules that say *how and when* the
entity's rules are invoked — use cases control the dance of the entities (Ch. 20). It describes the
interaction, not the interface: from a use case alone it must be impossible to tell whether the
system is on the web, on a thick client, on a console, or a pure service. If a transport decision is
readable out of it, the decision is in the wrong module.

## Direction Between the Two

Use cases depend on entities; entities do not depend on use cases (Ch. 20). The reason is level, not
prestige: a use case is specific to one application and therefore close to that system's inputs and
outputs, while an entity is a generalisation usable by several applications and therefore farther
from them. Entities are the most depended-upon, least-changed end of the graph — a high-level concept
that knows nothing of the lower-level concepts that control it.

## Field Opacity: A Use Case Must Not See an Entity's Fields

*(The book does not use the phrase "field opacity"; the rule below is its paraphrase of Ch. 20's
"the interface of the Entity consists of the functions that implement the Critical Business Rules"
combined with Ch. 22's ban on entity objects crossing a boundary.)*

An entity's interface *is* its rules. A caller that reads and writes the entity's data has bypassed
those rules and turned the entity into a shared data structure — which is how one actor's change
starts breaking another's and how tramp data and defensive conditionals get introduced. Two
consequences to check for:

- **Entity instances do not cross a boundary.** What crosses is an isolated, simple data structure in
  the shape the inner circle wants (Ch. 22) — never an entity object and never a database row shape.
- **Request and response models derive from nothing.** They are not framework request or response
  types, carry no web or SQL notions, and must not reference entity objects even when the data looks
  the same. The book's phrasing is direct: "Avoid this temptation!" The two change for different
  reasons, so tying them together violates the Common Closure and Single Responsibility Principles,
  and the result is tramp data and conditionals (Ch. 20).

| Across this line | Allowed shape | Never |
|---|---|---|
| outer → use case (input) | a plain request structure the use case owns the shape of | a persistence row, a transport request object, an entity instance |
| use case → outer (output) | a plain response structure | an entity instance, a row, a view model |
| outer → entity | a call that asks for a rule to be applied | attribute access, or a DTO that mirrors the fields |
| use case → entity | rule invocation | direct field reads and writes |

## Placement on the Arrow

| Thing | Depended on | Concrete? | May depend on |
|---|---|---|---|
| Entity (critical rules) | most, changes least | most abstract | nothing outside itself |
| Use case (application rules) | less | abstract-ish | entities, and interfaces it owns |
| Adapters (presenters, controllers, gateways) | little | concrete | use cases, its own frameworks |
| Frameworks, drivers, I/O | none | concrete and volatile | anything inward |

If an entity has grown a dependency on a persistence or transport library, the arrow points outward
and the defect is the one `dependency-rule.md` describes — move the dependency out, do not decorate
the entity.

## Decision Table: Where Does This Rule Live?

| Question | Entity | Use case |
|---|---|---|
| Would the rule still make sense under a different application? | yes | no |
| Does it constrain the sequence of screens, steps or validations of *this* system? | no | yes |
| Is it a business invariant (interest, inventory counts, entitlement), independent of any flow? | yes | only if it decides *when* the invariant is checked |
| Does it name a user action, a session, a workflow or an approval step? | no | yes |
| Does answering it require knowing the transport, the framework or the schema? | then it is neither: it is a detail, and it moves outward |

The Python web-service form of this layering — one slice per use case, a pure domain module, and
conversion at the slice boundary — is owned by the `vertical-slice-architecture` skill. This file is
the *why*; its pitfalls belong there.

## Verification

- The entity's rules can be exercised by a test that constructs nothing but the entity itself.
- The use case runs with entities and nothing else — no database, no HTTP server, no framework
  started.
- Every public function on the entity is a rule, not an accessor: a reader can tell what invariant it
  enforces from its name alone.
- No signature inward of the use-case layer mentions a persistence type, a transport request or
  response type, or a framework type.
- Nothing in the entity module names a use case; control flows in one direction only.

## See Also

- `dependency-rule.md` — the arrow tests these modules must pass.
- `solid.md` — the symptoms that tell you an entity and a use case have fused.
- `boundaries.md` — where the use-case line becomes a real interface.
- `cheatsheet.md` — policy-versus-detail and behaviour-versus-fields as lookup tables.
