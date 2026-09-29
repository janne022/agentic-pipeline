---
name: clean-architecture
description: "Boundary and dependency-rule design for service layers."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [architecture, boundaries, dependency-rule, solid, design-principles]
    related_skills: [pipeline-worker, frontend-ux, gatekeeper]
---

# Clean Architecture Skill

Distilled from Robert C. Martin, *Clean Architecture: A Craftsman's Guide to Software
Structure and Design* (Prentice Hall, 2017). Chapter numbers below are the book's.

This is the **principle** layer, and it carries no mechanics on purpose. How a dependency
is satisfied at runtime — the wiring, who constructs what — belongs to
`dependency-injection`; the Python web-service realisation of this same shape, one slice
per use case with a pure domain module, belongs to `vertical-slice-architecture`. Load
this one when the question is *where the line goes, and why*.

The whole book fits in one sentence: **the direction of the source-code dependencies is
the architecture** — and holding that direction is not more expensive than ignoring it,
it is cheaper per change.

## When to Use

- Deciding where a component boundary goes, or whether one is warranted at all.
- An import points the wrong way: a domain module naming a framework, an ORM, a vendor
  type or a wire format.
- Reviewing a diff: does the arrow the change adds point inward?
- Splitting, merging or re-layering a service, or a cycle has appeared in the import graph.
- Judging whether a feature is expensive *because of the shape* of the code.

Don't use for: wiring mechanics (`dependency-injection`), slice layout and its pitfalls
(`vertical-slice-architecture`), UI verification (`frontend-ux`), or an import fix that
raises no direction question.

## The Rule in Four Lines

1. **Source-code dependencies point inward, toward higher-level policy.** Nothing in an
   inner circle may name anything in an outer one — a function, a class, a variable, or a
   data *format* the outer one generates.
2. **Level is distance from the inputs and outputs.** The thing farthest from I/O is the
   highest policy; the I/O itself is the lowest.
3. **Data crossing a boundary takes the shape the inner circle wants** — never an entity,
   a database row, or a framework request object.
4. **A boundary exists to hold a change.** If nothing on either side changes for a
   different reason, the interface protects nothing.

## Procedure

1. **Name the policies, then rank them by distance from I/O.** One line per policy, saying
   what it is far from. Completion criterion: every component in the change has a stated
   level, and the highest-level one is named.
2. **Write the arrow set before writing code.** For each dependency the change adds, say in
   one sentence who depends on whom. Completion criterion: no added dependency points from
   a higher level to a lower one, and every crossing that must go outward has an interface
   named on the inner side.
3. **Decide whether the change needs a boundary at all**, using the change-axis test in
   `references/boundaries.md`. Completion criterion: either nothing is drawn, or the two
   sides have two different reasons to change, stated in one clause each.
4. **Pick the cheapest boundary form that holds the change** — full, partial, facade or
   none. Completion criterion: the chosen form and the cost it defers are recorded in the
   PR or the task comment.
5. **Keep the data crossing simple and inner-shaped.** Replace any entity, row or framework
   request object in a signature with a plain input/output structure. Completion criterion:
   grep the inner module for outer import paths and vendor names and find none.
6. **Make the use case runnable without its details.** Completion criterion: a test
   exercises the policy with no database, no HTTP server and no framework started.
7. **Re-read the arrow set after the change.** Completion criterion: no cycle in the
   component graph, and stability still decreases along every arrow.

## References

| File | Read it when |
|---|---|
| `references/dependency-rule.md` | you need the rule stated formally, or you have a graph and want to know which arrow is wrong |
| `references/solid.md` | you see a symptom — duplicated logic, an `if` in the caller, a fat interface — and want the dependency defect behind it |
| `references/entities-and-use-cases.md` | you are deciding what is a business rule, what a use case owns, and what may cross that line |
| `references/boundaries.md` | you are drawing, sizing or deferring a boundary; or a service-versus-monolith question is on the table |
| `references/cheatsheet.md` | you need a decision table fast: policy or detail, which arrow, which boundary, which decoupling mode |
| `references/glossary.md` | a term in the other files needs one line and a pointer to its owner |

## Pitfalls

- **A boundary that inverts but holds nothing.** Reciprocal interfaces around code that
  always changes together is ceremony with upkeep and nothing bought. The test is the
  change axis, never the elegance of the diagram.
- **Confusing data flow with dependency direction.** Control may cross outward while every
  source dependency points inward; that opposition is the whole trick (see
  `references/dependency-rule.md`).
- **Passing the entity or the row across.** It drags the outer circle's change reasons into
  the inner one, and reappears later as tramp data and conditionals.
- **Deciding the topology early.** Three tiers, a message bus or a service split chosen
  before the use cases are known is a decision the architecture then carries for years.
- **Letting a partial boundary rot.** Without a reciprocal interface, nothing but
  discipline stops a backchannel, and the separation is expensive to restore.
- **Assuming a service boundary is architecture.** Distribution moves coupling onto the
  network; it does not remove it.
- **Layers as the goal.** The shape should show the use cases, not the framework.
- **Organization mistaken for encapsulation.** A folder tree enforces nothing by itself: if
  nothing can be hidden, every layering style compiles to the same program. Make the rule
  mechanical — the language's access control where it can express it, a source-tree split
  where it cannot.

## Verification

- For every dependency the change adds you can say which side is higher-level, out loud.
- The inner modules name no outer type, path or format.
- Every interface you introduced is owned by the inner side and implemented by the outer one.
- The cost of the change tracks its scope, not the shape of the system.
- The policy is exercised by a test that starts no infrastructure.
