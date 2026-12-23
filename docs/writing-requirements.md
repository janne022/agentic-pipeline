---
doc_id: writing-requirements
kind: feature
title: "Writing requirements the pipeline can check"
status: current
covers:
  - src/agentic_pipeline/spec_lint.py
  - src/agentic_pipeline/testing_contracts.py
  - src/agentic_pipeline/pytest_plugin/apipe_cases.py
file_hashes:
  - 6dbd4dca673b src/agentic_pipeline/pytest_plugin/apipe_cases.py
  - 750120cf2cfa src/agentic_pipeline/spec_lint.py
  - 858871306bd0 src/agentic_pipeline/testing_contracts.py
fingerprint: sha256:c7149a020ad61d624512c75223f960aa6e1709bc20482b71f389944e591647b5
---

# Writing requirements the pipeline can check

The pipeline checks a contract, so write one that a machine can check. Run
`apipe spec lint <contract.json>` before approval. It is advice: it exits 0
with findings, 2 for unreadable JSON, and never changes what validation
accepts. Add `--json` for a stable machine-readable list.

## Five habits

1. **Describe the finished product, not the work.** "A member can save a note and
   the next read returns it", not "implement the notes table".
2. **Make acceptance checkable.** Each requirement needs a `scenario` assurance
   (a named case) or a `gate` assurance (a command). `review` alone is human
   judgment and lints as `acceptance-not-checkable`.
3. **Say what is refused.** Every requirement needs a negative case: bad input,
   forbidden actor, missing record. List it in the milestone `failure_case_ids`.
4. **State invariants with a method.** "A member never reads another tenant's
   notes", with `verification` one of the `METHOD_LAYERS` names (unit,
   integration, property-based, security, review, gate, ...).
5. **Name the failure mode of every state change.** A requirement or invariant
   that changes state needs a failure case for when the change cannot complete.

Replace "should", "fast", "robust", "user-friendly" with a number or an exact
observable result in the same sentence.

## Worked example

`tests/v2/fixtures/spec_lint_clean.json` is a complete contract that passes
`validate_planning_outputs` and lints clean:

```
apipe spec lint tests/v2/fixtures/spec_lint_clean.json
```

## A bad version, rule by rule

| Change to the example | Rule that fires |
|---|---|
| assurance becomes `{"kind": "review", ...}` | `acceptance-not-checkable` |
| drop `empty-note-is-refused` and the other refusal case | `requirement-no-negative-case` |
| empty `failure_case_ids` on a `db`/`api` milestone, or text like "can delete a note" on a milestone without one | `transition-no-failure-mode` |
| description "Reads should be fast." | `vague-term` |
| invariant `verification` set to something outside the method list | `invariant-no-method` |
| a milestone `case_ids` entry no coverage row links | `orphan-acceptance-case` |
| a demanded layer in which the milestone has no case | `layer-without-cases` |
| a stated `contract_sha256` that differs from the computed hash | `contract-hash-mismatch` |

## How the rules decide

Heuristics are conservative; a finding is a prompt, not a verdict.

- `transition-no-failure-mode` first uses the schema: a milestone with a
  `db`, `api`, `auth` or `controller` surface marks its requirements and
  invariants as state changes. As a fallback it matches mutation verbs (create,
  update, delete, persist, approve, submit, transition, write, merge, remove) in the text. The
  message says `schema` or `keyword`.
- `requirement-no-negative-case` accepts a case that is a milestone failure case
  or whose id contains reject, deny, forbid, refus, invalid, unauthorized, fail,
  error, negative or cross-tenant.
- `vague-term` fires per sentence only when there is no digit, `within`,
  `at most`, `at least`, `p95`-style percentiles, `percent`, `ms`, `second(s)`, `minute(s)` or `%` in that sentence.

## Tag the test that proves each case

Verification runs a slug case (such as `note-is-saved-and-read-back`) in the
check of the layer its `coverage` entry declares, and finds its tests by a marker:

```python
@pytest.mark.case("note-is-saved-and-read-back")
def test_note_round_trip(): ...
```

Tag every test that proves the case. The `apipe_cases` plugin, loaded
with `-p`, runs `--case <slug>` (repeatable) and registers the marker, so
`--strict-markers` repos work. A case with no tagged test fails verification
(exit code 40, naming the case); it never passes. A case with no `coverage`
layer, or a layer the strategy has no check for, is refused. A
`dotted.module::test` id still names a test directly: it runs in the check of
each layer its `coverage` rows name, and in the unit check when none does (#682).
`apipe spec lint <contract.json> --repo .` advises (`case-no-tagged-test`,
best effort grep for the marker) about milestone cases no test is tagged with.
The runner is Python pytest only; other runners are a follow-up. Tests run as
`uv run --project <worktree> python -m pytest`, so the target repo needs pytest
available in its own environment (a dependency or dev group).

## Risk, surfaces and invariants choose the layers; each needs a case (#676)

A milestone's `risk`, `surfaces`, `visible_behavior` and invariants decide which
verification layers it must pass. `unit` is always required. `db`, `api`, `auth`
or `controller` add `integration`; `bdd` adds `bdd-acceptance`; `ui` or
`visible_behavior` add `browser-e2e`, `accessibility` and `visual-regression`;
`risk: high` or a `db`/`auth` surface add `security`; an invariant adds the layer
of its `verification` method. An omitted `risk` is `high` and omitted `surfaces`
is `["controller"]`, so such a milestone needs `unit`, `integration` and `security`.

Each demanded layer runs the milestone's own cases that a `coverage` row declares
in that layer, nothing else. A case may appear in several coverage rows to cover
several layers. The pipeline's default cases (the PostgreSQL case, the served
harness case) run only when a contract's coverage lists them. `approve-contract`
refuses a milestone with a demanded layer and no case of its own in it
(`layer_without_cases`), naming the milestone, the layer and why it is demanded.
`apipe spec lint` reports the same finding (`layer-without-cases`) before
approval. Either add a case in that layer, or change `risk` or `surfaces` on
purpose; do not add a layer's case only to silence the check.

Source of truth for the rules: `src/agentic_pipeline/spec_lint.py`.
