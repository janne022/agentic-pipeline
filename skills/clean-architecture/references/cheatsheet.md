# Cheatsheet

Lookup tables for the decisions this skill exists to make, in the order a design question usually
arrives. Each row is a test you can run on a real diff; the owning reference carries the reasoning and
the chapter receipts.

## 1. Policy or Detail? (Chs. 15, 19)

| Ask about the concept | Policy | Detail |
|---|---|---|
| Would the business state this rule with no computer in the room? | yes | no |
| Does it name a vendor, product, protocol, driver, file format or deployment tool? | no | yes |
| Would a library, platform or browser release make it change? | no | yes |
| Does it exist so people or systems can talk to the rules — I/O, storage, transport, UI? | no | yes |
| Would it survive a rewrite of every mechanism in the system? | yes | no |
| Is it far from, or close to, the inputs and outputs? | far — higher level | close — lower level |

Policy goes inward and is named in domain words. Detail goes outward, behind an interface the policy
owns. A statement with a mechanism in it ("the quote is serialised as JSON over HTTP") is a detail
even when the mechanism is load-bearing today.

## 2. Which Way Must the Arrow Point? (Chs. 8, 19, 22)

| Arrow in the source | Verdict | First move |
|---|---|---|
| an outer module names an inner one | correct | nothing — this is the direction everything else is arranged around |
| an inner module names an outer type, vendor or driver | violation | declare the interface on the inner side; the outer side implements it |
| an inner module reads a structure the outer side defines (a row, a payload, a generated DTO) | violation | define the crossing data in the inner shape before it enters |
| a component depends on one that is more unstable than itself | violation (SDP) | invert the edge, or move the volatile part behind an interface the stable side owns |
| two modules import each other | cycle | invert one edge, or extract the module both sides may depend on |
| a runtime call travels outward while the source dependency stays inward | correct, and the normal case | keep it — control flow and dependency direction are allowed to oppose each other exactly here |
| a source dependency follows the runtime call outward | violation | this is the one shape the rule forbids outright |

Level, not data flow, sets the direction: the closer a module is to the inputs and outputs, the lower
it is, and dependencies run from lower to higher (`dependency-rule.md`).

## 3. Does This Crossing Deserve a Boundary? (Chs. 17, 24, 25)

| Test | Yes | No |
|---|---|---|
| Can you name the reason each side changes, in one clause each? | keep deciding | no axis of change — extract a function, not an interface |
| Do the two sides change at different rates as well as different reasons? | a full boundary earns its cost | a partial form, or none |
| Does one side's change force the other's rebuild, retest or redeploy today? | measure it; that cost is what the boundary removes | the boundary is speculative |
| Are you deferring a decision you are not forced to make yet? | the shape is earning its keep | defer by shape, not by interface count |
| Will the crossing be chatty or synchronous on a hot path? | keep it in one address space | a stronger form is affordable |
| Would the sides stay separate if nobody were watching? | the interface is doing the work | it is a convention — enforce it or drop it |

Which form to take (full, skip the last step, one-dimensional, facade, none) and which decoupling mode
to enforce it at are in `boundaries.md`; the cost tables there are the input to this one.

## 4. Behaviour or Fields? (Ch. 20)

| Symptom in the code | What has happened | Move |
|---|---|---|
| a caller reads or writes an entity's data directly | the entity's rules were bypassed; the data structure is shared state again | replace the access with a function that applies the rule |
| a request or response model references an entity | two things with different change reasons are tied together | give the crossing its own plain structure, in the inner shape |
| a DTO mirrors an entity's fields one for one | the mirror will be kept in sync for as long as the model changes | delete the mirror, or turn it into a rule invocation |
| a transport or persistence type appears in an inward signature | an outer format has crossed the line | re-shape the data before it enters |
| a public function on the entity is a getter or setter | the interface is data, not rules | fold it into a rule, or move it out of the entity |
| you cannot tell from a function's name which invariant it enforces | the same defect in naming | rename to the rule, or split the function |
| an entity module names a use case | the arrow is reversed | invert it; entities never know who calls them |

An entity's interface *is* its rules, and entity instances do not cross a boundary — see
`entities-and-use-cases.md` for the shapes allowed at each side.

## 5. The Five SOLID Symptoms and the First Move (Chs. 7–11)

| Symptom you can see | Letter | First move |
|---|---|---|
| two actors' changes colliding in one file | SRP | split by the actor who asks for the change; share plain data, not behaviour |
| a new variant forces an edit inside the thing meant to be closed | OCP | put an interface on the protected side; the variant implements it |
| a caller branches on which implementation it holds | LSP | make the interface's semantics the contract; move the variance into data |
| a client is recompiled, revalidated or redeployed for an operation it never calls | ISP | split the interface per client; depend only on what you call |
| an import of a concrete *and volatile* module inside a high-level one | DIP | declare the interface on the using side; the volatile module implements it |
| change must be released across several modules that changed together | CCP | gather what changes together at the same time |
| a release forces revalidation of things that did not change | CRP | don't depend on things you don't need |

`solid.md` carries the defect behind each symptom, the two symptoms SRP names, and the note that only
SRP is symptom-framed in the book — the five-row form is this skill's synthesis.

## See Also

- `dependency-rule.md` — the rule and the arrow tests these tables compress.
- `solid.md` — the full diagnosis behind table 5.
- `entities-and-use-cases.md` — the shapes behind table 4.
- `boundaries.md` — the form and mode decisions table 3 defers to.
- `glossary.md` — a term in any of the above, with the file that owns it.
