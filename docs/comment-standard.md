---
doc_id: comment-standard
kind: reference
title: Comment and documentation standard
status: current
covers:
  - scripts/comment-budget.py
  - tests/test_comment_budget_gate.py
file_hashes:
  - e604452954ad scripts/comment-budget.py
  - 71315fd8ac21 tests/test_comment_budget_gate.py
fingerprint: sha256:1d949ecc0aa7a13fc399fe3b7d95ee9fa3efbca532759348655a4c1494e3c568
---

# Comment and documentation standard

**Rule:** code carries the contract. Markdown beside the feature carries the WHY.

A reader who opens `graph_view.py` should be able to understand what a function does
in thirty seconds. Everything else — the history of the design, the alternatives
rejected, the measurements that justify a threshold, the reasoning behind a decision —
belongs in a markdown file next to the feature, linked from the code in one line.

## Why this exists

Measured on 2026-09-27 across the open PRs in this repository:

| what | measured |
|---|---|
| `#` comments on `main` | 24 lines of 1636 — **1%** |
| `#` comments across 10 open PRs | 836 of 16636 added lines — **5%** |
| longest `#` block found | 9 lines |
| docstrings in PR #38's changed files | 39, of which **21 over 600 chars** |
| docstrings over 200 chars per PR | 15–34 |

The complaint was "too many long formatted comments", and the measurement agrees about
*where* — but not about `#` comments. Those are fine. The mass is in **docstrings**,
and the difference is not length: it is whether the text describes the code or the
project.

## The distinction that matters

A **comment** explains the line it sits on. It is worthless the moment you separate it
from the code, so it stays.

> ```python
> # An `only=` name that selects nothing means the caller asked for a gate this repo
> # cannot run. Filtering it away leaves an empty plan, and an empty plan is
> # indistinguishable from a clean run: `gates: []`, exit 0, on a diff that may contain
> # a real hit. Since every generated CI job invokes the ladder with its own name as
> # the sole `only=` value, that is a green job that ran nothing.
> ```

This is dense with specifics, and every sentence is about the next line of
code. Correct. Leave it.

A **document** explains the project. It survives being moved, which is exactly the
problem — a reader has to reconstruct the context to use the code at all.

> ```
> The history of this module began when the graph projection was first considered, and
> several designs were evaluated before the current one was chosen. The earlier approach
> would have been simpler, but it could not represent the relationship between a
> decision and the code that it governs, which is the central concern of this whole
> subsystem and the reason that the third design was ultimately chosen over the second.
> ```

Nothing there is about a line of code. It is a markdown file.

## Where the prose goes

Beside the feature, named for what it is:

```
docs/
  graph-projection.md          # what it does, how to use it
  decisions/
    0004-decision-records.md   # the decision, its alternatives, its date
```

Link it in one line, and link it only once:

```python
# Rationale and rejected alternatives: docs/decisions/0004-decision-records.md
```

The repo graph makes this queryable: `apipe graph query --repo . documentation <symbol>`
resolves a symbol to the markdown that documents it (PR #37,
`DOCUMENTED_BY` / `RATIONALE_FOR` / `SUPERSEDES`). A decision record that a superseded
record points away from is a decision record the reader will not contradict.

## The gate

`scripts/comment-budget.py` enforces the rule mechanically, because an instruction did
not change what was written. It is not part of the gate ladder or the generated CI:
you run it by hand, and its tests run with the unit tests.

```bash
python3 scripts/comment-budget.py src/  # whole files
gh pr diff 38 | python3 scripts/comment-budget.py --diff
```

With `--diff` it judges **added lines only** — existing bloat is not a new PR's
business. Given files or directories it judges whole `.py` files (`docs/` is skipped).
It reports two kinds:

- **docstring** over 600 chars that reads as prose, and any docstring over 1800 chars.
  A long *signature* is the contract and stays; a long *narrative* is a document in
  the wrong place.
- **`#` block** over 6 lines that reads as prose, in `.py` and `.pyi` files. Length
  alone never triggers this: a 9-line code-explaining note passes, a 9-line narrative
  does not.

How it tells them apart is `prose_ratio`: a line is narrative when it reads as a
sentence and carries no code reference — no backticked identifier, path, flag, call, or
`exit N`. A block over the ratio is a document.

`tests/test_comment_budget_gate.py` is the check that the `unit` job runs
(`scripts/test_comment_budget.py` is a standalone self-check): a code-explaining
`only=` note must pass, a history narrative must fail. If a future change breaks that
distinction, the test fails rather than the rule quietly inverting.

## What stays in the code

Never move these out:

- the signature and the types it takes
- what a function returns, and what happens when it fails
- a `why` that only makes sense on the line it annotates
- a pointer to the doc, once

Never move these in:

- design history and rejected alternatives
- measurements, thresholds, and their justification
- decision records with dates and authors
- anything a reader would need *before* reading the code, not *while* reading it
