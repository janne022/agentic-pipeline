# Data as code, code as data

> Another striking aspect of the evaluator is that it acts as a bridge between the data objects that
> are manipulated by our programming language and the programming language itself.
> — SICP §4.1.5 Data as Programs, epub `index_split_033`

To the caller, a written expression is something to execute; to the evaluator it is "simply a list …
of three symbols … to be manipulated according to a well-defined set of rules" (§4.1.5,
`index_split_033:775`). Both descriptions are true of the same object. That is what makes an
evaluator "a very special machine that takes as input a description of a machine" — "our evaluator
is seen to be a universal machine" (§4.1.5, `index_split_033:709`, `:729`).

Three pieces make language and data interchangeable:

| Piece | What it buys | Receipt |
|---|---|---|
| **Quotation** | the syntax of the language becomes manipulable as data — compound objects built out of symbols | §2.3.1 Quotation, `index_split_013:2019` |
| **Data abstraction** | data is "defined by some collection of selectors and constructors, together with specified conditions", so even a pair can be procedures | §2.1.3 What Is Meant by Data?, `index_split_012:129`, `:175`–`:203` |
| **The evaluator as a program** | a data description of a machine, given to the evaluator, configures it to emulate that machine | §4.1.5 Data as Programs, `index_split_033:709` |

Explicit evaluation makes the bridge callable: the language exposes an `eval` primitive taking an
expression plus an environment, so a program can build a data object and ask for its value (§4.1.5,
`index_split_033:779`). "That the user's programs are the evaluator's data need not be a source of
confusion."

## The cost: an eval-shaped entry point is a trust boundary

Data-as-code means anything that can reach the entry point can describe work. That is the feature
(templates, rules, plugins) and the risk (arbitrary evaluation). The boundary is an **allow-list
written down next to the entry point** — the legal forms, not the forbidden ones. A deny-list is not
a boundary, because it must enumerate every future bypass.

## Decision rule — errors at the boundary

| Input | Behaviour |
|---|---|
| value outside the allow-list | structured error naming the rejected form; no evaluation |
| expression that fails midway | error naming the expression and the environment it was evaluated in |
| delayed value forced twice without memoization | documented per site: either repeat the work, or memoize |
| a source that raises while being consumed | let it propagate; do not swallow it to keep a stream lazy |

Rule: **validate against the allow-list before evaluating, and fail with the form's name.** An error
raised from inside an evaluator leaks the host language and the internal shape of the thing the
evaluator abstracts.

## Modern applications (not SICP)

- **Config, rule, query, and template interpreters** — the input is data that the program turns into
  work. The allow-list is the contract; the classifier is the validator.
- **Plugin loaders** — a dispatch table keyed by name is data-as-code with the entry points
  deliberately enumerated; the table *is* the allow-list.
- **Macro systems and code generation** — building code as data and handing it to an evaluator.
  Whether the built form is inspected against an allow-list is the security question.
- **Serialized pipelines** — a stored description of steps is code-as-data; running it is
  data-as-code, with the same allow-list requirement.

**Boundary:** how data *flows* between systems and what consistency it carries is
`data-intensive-design`. This reference is only about the moment a data value becomes evaluated
work.

## Receipts

| Claim | Section heading | EPUB member |
|---|---|---|
| the evaluator bridges data objects and the language; the user's list is the evaluator's data | §4.1.5 Data as Programs | `index_split_033` :769, :775, :779 |
| evaluator = a machine that emulates a described machine; the universal machine | §4.1.5 | `index_split_033` :709, :711, :729 |
| data is defined by selectors, constructors and conditions | §2.1.3 What Is Meant by Data? | `index_split_012` :129, :175–:203 |
| symbols and quoted structure as data | §2.3.1 Quotation | `index_split_013:2019` |
