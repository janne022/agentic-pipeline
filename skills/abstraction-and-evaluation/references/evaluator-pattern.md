# The evaluator pattern

> An evaluator (or interpreter) for a programming language is a procedure that, when applied to an
> expression of the language, performs the actions required to evaluate that expression.
> — SICP §4.1 Metalinguistic Abstraction, epub `index_split_031`

A program that decides what input *means* is an evaluator. SICP's framing is stronger than that:
"the evaluator, which determines the meaning of expressions in a programming language, is just
another program" (§4.1, `index_split_031:347`), and "we can regard almost any program as the
evaluator for some language" (`:353`). The evaluator is not a tool *about* the semantics; it **is**
the operational definition of them — the codebase describes a different language by describing a
changed evaluator, not by writing a specification next to it (§4.2, `index_split_033:1491`).

## The shape

Every evaluator is two procedures and a cycle:

| Piece | Job |
|---|---|
| classify (`eval`) | expression + environment → value: recognise the expression's form, then act |
| apply | procedure + argument values → value: primitives run; a compound extends its environment and evaluates its body |
| the cycle | evaluate subexpressions, apply, which yields new expressions to evaluate, until variable lookups and primitives are reached |

> The evaluation process can be described as the interplay between two procedures: eval and apply.
> — §4.1.1 The Core of the Evaluator, `index_split_032:5`

Expressions are "reduced to procedures to be applied to arguments, which in turn are reduced to new
expressions to be evaluated in new environments" (§4.1, `index_split_031:455`). Language-neutral
shape — semantics only, not an implementation:

```
eval(expr, env):
    if expr is self-evaluating: return expr
    if expr is a variable:      return lookup(expr, env)
    if expr is a special form:  return eval_special_form(expr, env)
    otherwise (a combination):  return apply(eval(operator(expr), env),
                                              eval_each(operands(expr), env))

apply(proc, args):
    if proc is primitive: return invoke_primitive(proc, args)
    return eval_sequence(body(proc),
                         extend(environment(proc), parameters(proc), args))
```

The evaluator is the only place that knows the language's rules. Callers pass data in and get a
value back, so the branches that used to be spread over every call site live in one function that
can be tested directly.

Because the classifier is written against abstract syntax predicates rather than concrete text,
the evaluator is representation-independent by construction: "we can change the syntax of the
language by using the same evaluator, but with a different collection of syntax procedures"
(§4.1.1, `index_split_032:11`).

## Decision rule — evaluator or plain data

| Input shape | Build | Why |
|---|---|---|
| one fixed format with a handful of cases | data plus a match | an evaluator adds a language you must then document |
| user-authored rules that combine | an evaluator: classify, then apply | the semantics will grow; the classify/apply split is the extension point |
| templates with placeholders | a tiny evaluator over an expression tree | classification and application are the two hooks you need |
| plugins selected by name | a dispatch table keyed by name | the table is also the allow-list, so it is the security boundary |
| a query language assembled at runtime | an evaluator that returns a value, not a string | building text and re-parsing it is data-as-code with no validator |

Rule: **write the evaluator when the set of legal forms will grow; otherwise keep the forms as
data.** An evaluator written for a fixed format is a language nobody asked for, and its allow-list
is usually the part that goes stale.

## Modern applications (not SICP)

- **DSL, config format, rule engine, template language** — a user supplies text or data and the
  program decides what it means. That decision is the evaluator; the next legal form goes into the
  classifier, nowhere else.
- **Plugin loader** — selecting a plugin by name is the dispatch-table row above, and that table is
  the set of things the loader will build (see `data-as-code.md`).
- **Parser and evaluator split** — separation is possible because the classifier works on parsed
  form, not on source text (§4.1.1, `index_split_032:11`). Reparse in the evaluator and the split is
  gone.

**Boundary:** what a program *means* is this skill. Which object gets constructed and how long it
lives is `dependency-injection`. Building a small complete system before a general one is the same
instinct as a small evaluator, but the folder and slice layout rules are
`vertical-slice-architecture`.

## Receipts

| Claim | Section heading | EPUB member |
|---|---|---|
| evaluator definition; evaluator is just another program; almost any program is an evaluator; "the discipline of constructing appropriate descriptive languages" | §4.1 Metalinguistic Abstraction (intro) | `index_split_031` :339, :347, :353, :365 |
| metacircular = written in the language it evaluates | §4.1 The Metacircular Evaluator | `index_split_031:423` |
| the eval/apply cycle; Figure 4.1 "The eval-apply cycle exposes the essence of a computer language." | §4.1, Figure 4.1 | `index_split_031:455`, `:491` |
| eval and apply are the two critical procedures | §4.1.1 The Core of the Evaluator | `index_split_032:5` |
| representation-independent abstract syntax | §4.1.1 | `index_split_032:11`–`:17` |
| a language is redesigned by editing the evaluator | §4.2 Variations on a Scheme — Lazy Evaluation | `index_split_033:1491` |
