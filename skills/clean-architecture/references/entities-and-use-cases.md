# Entities and Use Cases

The domain core is not a data model. It is **behaviour and rules**, and it is the least
coupled thing in the system: nothing else may be named by it, and everything else may depend
on it (Chs. 20 and 22).

## Two Kinds of Business Rule

| | Critical Business Rule | Application-specific rule |
|---|---|---|
| Test | would make or save money with an abacus, without a computer | makes sense only inside the automated system |
| Example (Ch. 20) | the bank charges N% interest on a loan | do not show the payment estimate until contact data is verified and the credit score clears the cutoff |
| Lives in | an **Entity**, bound to its Critical Business Data | a **Use Case** |
| Knows about | nothing outside itself | the Entities it drives |
| Change drive | the business itself | how the application operates |

An Entity is "pure business and nothing else" (Ch. 20): not a database shape, not a UI shape,
not a framework shape. It may be a class, or a module of functions and data — all that is
required is that the rules and the data they operate on are bound together in one separate
unit. If the same rules would apply in a manual process, they are entity material.

A **Use Case** describes the way the automated system is used: the input provided, the output
returned, and the processing steps that produce it (Ch. 20). It contains the rules that say
*how and when* the Entity's critical rules are invoked — "use cases control the dance of the
Entities". From a use case alone it must be impossible to tell whether the system is a web
app, a thick client, a console tool or a service. If you can read a transport decision out of
it, it is not the use case.

## Direction Between the Two

Use cases depend on Entities; Entities do not depend on use cases (Ch. 20). The reason is
level, not prestige: an Entity is a generalisation usable by several applications and so sits
farther from any one system's inputs and outputs, while a use case is specific to this
application and therefore closer to them. Entities are the stable end of the main sequence —
the most depended upon and the most abstract.

## A Use Case Must Not See an Entity's Fields

The entity's interface *is* its rules. A caller that reads and writes the entity's data has
bypassed those rules and turned the entity into a shared data structure — which is how one
actor's change starts breaking another's, and how tramp data and defensive conditionals get
introduced. Two consequences to check for:

- **Do not pass Entity objects across a boundary.** What crosses is a plain data structure in
  the shape the inner circle wants (Ch. 22). The request/response models of a use case are
  simple structures that derive from nothing: not from a framework's request or response type,
  not carrying web or SQL notions, and **not referencing Entity objects** even though the data
  looks similar (Ch. 20). The Entity and the request model change for different reasons, so
  tying them together violates SRP and CCP and produces tramp data.
- **Do not let the outer layer reach into entity internals.** Outer code converts to and from
  its own structures at the boundary; the entity exposes rules, not fields.

| Across this line | Allowed shape | Never |
|---|---|---|
| outer → use case (input) | plain request structure, no framework ancestry | ORM row, HTTP request object, entity instance |
| use case → outer (output) | plain response structure | entity instance, database row, view model |
| outer → entity | a call that asks for a rule to be applied | attribute access, DTO that mirrors the fields |
| use case → entity | rule invocation | direct field reads/writes |

`vertical-slice-architecture` is the concrete realisation of this in Python/FastAPI — a pure
`domain/` module plus conversion at the slice boundary. This file is the *why*; that skill is
the *how*, and its pitfalls belong there.

## Placement on the Main Sequence

| Thing | Stability | Abstractness | Where it may depend |
|---|---|---|---|
| Entity (critical rules) | highest | highest | nothing |
| Use case (application rules) | high | high | entities, and interfaces it owns |
| Interface adapters (presenters, controllers, gateways) | low | low–mid | use cases, its own frameworks |
| Frameworks, drivers, I/O | lowest | none | anything inward |

If an entity has grown a dependency on a persistence framework or a transport library, the
arrow is pointing outward and the fix is in `dependency-rule.md`, not in the entity.

## Decision Table: Where Does This Rule Live?

| Question | Entity | Use case |
|---|---|---|
| Would the rule survive if the application were replaced by a different one? | yes | no |
| Does it constrain the sequence of screens, steps or validations of this system? | no | yes |
| Is it about a business concept's own invariants (interest, inventory counts, entitlement)? | yes | maybe — if it only decides *when* to check |
| Does it name a user action, a session, a workflow or an approval step? | no | yes |
| Does answering it require knowing the transport, the framework, or the schema? | then it is neither: it is a detail, and it moves outward |

## Verification

- The entity's rules can be exercised by a test that constructs nothing but the entity itself.
- The use case can be exercised with the entities and nothing else — no database, no HTTP
  server, no running framework.
- Reading the use case tells you what is returned and what must be true, and tells you nothing
  about transport or storage.
- No signature in the inner circle names an ORM type, a request/response framework type, or an
  entity's field.
