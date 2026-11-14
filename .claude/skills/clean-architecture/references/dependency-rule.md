# The Dependency Rule

> Source code dependencies must point only inward, toward higher-level policies.
> — *Clean Architecture*, Ch. 22

Nothing in an inner circle may know anything about an outer circle: no inner code may mention the
name of anything declared outside it — functions, classes, variables, or any other named software
entity — and no data *format* an outer circle generates (a framework's payload, a query result
shape) may be read inward (Ch. 22).

The rule is about **source-code** dependencies because those are the ones that force other modules
to be changed, recompiled and redeployed. A boundary is a firewall across which changes cannot
propagate (Ch. 17); a boundary crossing itself is only a function calling a function and passing
data across it (Ch. 18).

## Policy, Detail, and Level

Every system decomposes into two things (Ch. 15):

| Element | What it is | What drives its change | Level |
|---|---|---|---|
| **Policy** | the business rules and procedures — where the value of the system lives | the business changes its mind | high |
| **Detail** | whatever exists only so people and systems can talk to the policy: I/O devices, databases, web, servers, frameworks, protocols, messaging | vendors ship, teams pick tools | low |

**Level is distance from the inputs and outputs** (Ch. 19). Farthest is the highest policy: it changes
least often and for the most important reasons. Closest is the lowest detail: it changes often, with
urgency, and for less important reasons. Level is not a synonym for "abstraction" and not a rank of
worth — it is a rank of *what changes when*. Policies change for the same reasons at the same times
are at the same level and belong in the same component; policies that change for different reasons
belong in different components (Ch. 19).

The working test for the policy/detail split: **can the rule be stated without naming a mechanism?**
"The bank charges N% interest on a loan" is policy; "the loan quote is serialised as JSON over
HTTP/2" is detail. If a mechanism is load-bearing in the statement, the statement is a detail and it
belongs outward.

The resulting structure is a directed acyclic graph of components whose edges are compile-time
dependencies, and in a good architecture every edge points from lower level to higher (Ch. 19).
A higher-level module must remain usable without the lower one: `writeChar(translate(readChar()))`
puts the encryption policy at the mercy of the console, while naming `CharReader`/`CharWriter`
interfaces and letting `ConsoleReader`/`ConsoleWriter` implement them makes the console a plugin to
the encryption (Ch. 19).

## Direction-of-Arrow Tests

Run these on a diff or on an existing graph. Each one has a pass condition you can state out loud.

| # | Test | How to run it | Fails when |
|---|---|---|---|
| 1 | **Name test** | grep the inner module for every name it uses that is not declared inside it | it names an outer module, type, error class, config key or file format |
| 2 | **Data-format test** | find where an inner module reads or writes a structure some outer module produced | an inner circle parses a vendor payload, an ORM row or a framework's request object |
| 3 | **Swap test** | ask whether replacing the outer module would edit the inner one | yes — the arrow points outward, whatever the runtime does |
| 4 | **Who-asked test** | for each arrow `A → B`, ask "if B changes for its own reasons, must A change?" | yes, and B is not a policy A is built on |
| 5 | **Stability test** | compare instability `I = fan-out/(fan-in+fan-out)` at both ends of each arrow (Ch. 14) | a component depends on one that is *more* unstable than itself: depend in the direction of stability |
| 6 | **Volatility test** | is the target concrete *and* actively changing? | yes — that is the one shape the rule forbids outright (Ch. 11) |
| 7 | **Cycle test** | walk the component graph looking for a cycle | any cycle exists: invert one edge, or extract a component both sides depend on |

Test 3 is the one that survives a language with no declarations. A runtime call that no compiler can
see is still a dependency: if the inner code must be edited when the outer module is replaced, the
arrow is there and it points the wrong way.

## Reading a Graph

Ch. 14's three measurements turn "this feels tangled" into a specific defect.

| Metric | Formula | Reads as |
|---|---|---|
| Instability `I` | `fan-out / (fan-in + fan-out)` | 0 = depended on, responsible, hard to change; 1 = depends on everything, changeable at will |
| Abstractness `A` | `Na / Nc` (abstract types ÷ all types) | 0 = all concrete; 1 = all abstract |
| Distance `D` | `abs(A + I - 1)` | 0 = on the main sequence; 1 = as far off it as possible |

The **main sequence** runs from `(1, 0)` to `(0, 1)`: be as abstract as you are depended on. The two
zones of exclusion are `(0, 0)` — stable and concrete, which cannot be extended and cannot be changed,
the **zone of pain** — and `(1, 1)` — abstract and undepended on, which is dead abstraction.

Nonvolatile things in the zone of pain are harmless (a language's standard library, the OS: nobody
will change them capriciously). The metric bites in proportion to volatility, so read it as
"stable *and* volatile *and* concrete", not as a score to maximise.

## What May Cross a Boundary

Only isolated, simple data structures, in the shape the inner circle wants (Ch. 22). Not entity
objects, not database row structures, and nothing carrying a framework's traits — passing an outer
shape inward forces an inner circle to know an outer one, which is the violation the rule exists to
prevent. See `entities-and-use-cases.md` for what that means for request and response models, and
`boundaries.md` for whether the crossing deserves a boundary at all.

## Where an Arrow May Point at a Concretion

The rule is not absolute (Ch. 11): source code has to depend on concrete platform facilities, and
stable ones are tolerated because nobody changes them capriciously. The movement is
**away from volatile concretions** — the modules under active development — and the remaining
concrete dependencies are gathered into a small number of outer modules so the violation sits in one
place you expect to be dirty. How those modules receive what they construct is the subject of the
`dependency-injection` skill; this file stops at the direction.

## Worked Reading

Given `api/handlers/orders.py` importing `db/models.py` and a payment vendor SDK:

- `orders.py` is closest to the inputs and outputs, so it is the *lowest* level in that file.
- Both `db/models.py` and the vendor SDK are details, and volatile ones, so nothing holding a rule
  the business would state without a computer may depend on them.
- The arrows `orders → {db, vendor}` are correct as a level ordering. They are wrong the moment
  `orders.py` also holds the rule being exercised: that rule belongs in an inner module that names
  neither the ORM nor the vendor.
- Make the inner module call an interface it owns and let the outer code implement it. Swapping either
  outer thing is then a change in one file, and tests 1–3 above pass.

## See Also

- `solid.md` — the five symptoms that locate a broken arrow.
- `boundaries.md` — when a crossing earns an interface, and what it costs.
- `entities-and-use-cases.md` — the innermost modules this rule protects.
- `cheatsheet.md` — the same decisions as lookup tables.
