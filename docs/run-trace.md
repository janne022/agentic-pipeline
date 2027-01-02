---
doc_id: run-trace
kind: feature
title: "Run trace and intervention log"
status: current
covers:
  - src/agentic_pipeline/run_trace.py
file_hashes:
  - 8d04444336fc src/agentic_pipeline/run_trace.py
fingerprint: sha256:ded12fecb2ca2796082e15bfdf6d6d8b79620045d3f740896c2b7057507f909a
---

# Run trace and intervention log

Part of #265 (phase 0b). When output is wrong, name the station that let it
through and fix that station. The run trace is the instrument: it lists what
happened to one feature and attributes interventions and defects to stations.

The CLI is `apipe run-trace`. (`apipe trace` is the separate requirement to
evidence ledger and is unchanged.) Both read the controller database
(`--db`, default `.apipe/artifacts/pipeline-v2/controller.db`). Everything works
when the controller is driven by hand; no provider is needed.

`apipe analytics` puts these records next to the review findings and the activity
ledger and gives numbers per station across features: [analytics](analytics.md).

## Stations

A closed vocabulary. `gate` may carry a name as `gate:<name>` (for example
`gate:secrets`).

| Station | What it covers |
| --- | --- |
| `spec` | owner requirements, feature card, dependencies |
| `product-direction` | product direction approval |
| `planner-contract` | planner output, contract approval, model routing |
| `spec-verification` | independent spec-verification verdict |
| `worker` | implementation: schedule, lease, checkpoint, repair, failure attempts and their resolution, worker notes |
| `milestone-verification` | milestone verification requests and evidence |
| `ci` | CI notifications |
| `qa-review` | final QA admission, review verdicts, QA defects |
| `release` | landing and merge |
| `gate` | a diff gate (`gate:<name>`) |
| `pipeline-tooling` | the pipeline itself (bugs, blocked external) |

Each journal event type maps to a station in `run_trace.EVENT_STATIONS`. A test
fails if `controller.py` or one of its `_controller_*.py` modules emits an event
type that is not in that table. An event
type unknown to the table is shown under station `unknown` and listed under
"unmapped event types" in the report; it is never dropped.

## Recording during a trial

```
apipe run-trace note --feature F --kind intervention --station worker \
    --reason "fixed the failing import by hand" --ref <pr/commit/url>
apipe run-trace note --feature F --kind defect --station spec-verification \
    --found-at qa-review --reason "ambiguous requirement shipped" --ref PR#9
apipe run-trace note --feature F --kind observation --station ci \
    --reason "runner was offline" --code ci_admission_not_configured
```

- `intervention`: a person did something a station should have done. `--station`
  is the station whose job it was.
- `defect`: `--station` is the station that SHOULD have caught it; `--found-at`
  is where it was actually found. Found later in the pipeline than it should
  have been is counted as "found late".
- `observation`: anything worth keeping that is neither.
- `--code` records a refusal code that you saw outside the controller.

A note is a journal event `RUN_TRACE_NOTE`. It is append-only, does not change
the feature or its revision (so it never makes anyone's `--expected-revision`
stale), and journal replay still verifies. Recording the identical note twice is
a replay of the first (the idempotency key is derived from the content). To
record the same words twice on purpose, pass `--idempotency-key`. Reusing a key
for different content is refused with `idempotency_payload_conflict`.

## Reading the report

```
apipe run-trace report --feature F [--json]
apipe run-trace report --all [--json]
```

The timeline merges journal events (with stage changes `A -> B` taken from the
recorded feature state), spec-verification verdicts, failure-ledger attempts
with their classification and decision, controller refusals and notes. The same
records give the same report.

Its order is the order in which things happened, not the order of the time
stamps, because the machine's clock can jump:

- Journal entries are in journal sequence (`seq`), whatever their stamps say.
- Verdicts, attempts and refusals each keep the order of their own table.
- A failure attempt that stores its journal position comes after that journal
  event and before the next one.
- Every other row is placed between journal entries by its stamp. It is compared
  with stamps that never go back: the highest stamp so far in its own table and
  in the journal. A journal entry comes first when the two are equal. Without a
  jump this is by time; around a jump the place of such a row is an estimate.
  After a stamp that was ahead, later rows of that table without a journal
  position stay at that highest stamp until the clock passes it: with a refusal
  stamped 12:00 while ahead, one stamped 11:07 after the clock was set back is
  listed after a journal entry of 11:10.

An entry whose stamp is earlier than that of the entry before it from the same
source (the journal, or one table) is marked `clock-back` in the text and has
`clock_back: true` in `--json`. The stamp is shown as recorded. Do not trust a
duration across the mark, and note that a jump forward alone leaves no mark
until the clock is set back.

The summary gives interventions per
station, defects by escaping station and by where they were found, the
found-late count, refusal reasons per code (QA refusals and notes), controller
refusals per code and per station, failure attempts per classification, gate
results recorded, and structured QA findings (also timeline entries) by class,
`escaped_from` and disposition.

`--all` sums the summaries and lists refusal codes defined in `controller.py`
and the `_controller_*.py` modules that never fired, next to the codes that did, with counts. Treat that list as
"never fired in recorded features (not proof the rule is dead)": only refusals
since the `refusals` table existed are counted, and codes raised with a
non-literal first argument are not listed.

## Controller refusals

Every `ControllerError` that leaves a public `Controller` method is recorded in
the `refusals` side table (code, path, category, retryable, method, feature,
milestone, actor; never `provided` or payload values). It is written in its own
short transaction after the method's transaction rolled back, so it survives the
rollback. It is a side table, not a journal event: it changes no feature state or
revision and `verify_journal_replay` is unaffected. A cached idempotent success
is not a refusal. A refusal is not cached, so repeating a refused call is
refused and recorded again: once per call. Only the outermost public call
records, so a nested call counts once. If recording fails the failure is logged
and the original error is re-raised. The refusing method maps to a station in
`run_trace.REFUSAL_METHOD_STATIONS`.

Not yet included: product-direction approvals and test corrections (their tables
are not read yet), gate results unless noted, CI run details beyond the CI state.

## Worked example

```
$ apipe run-trace note --feature checkout --kind defect --station spec-verification \
    --found-at qa-review --reason "refund rule missing from requirements" --ref PR#9
$ apipe run-trace note --feature checkout --kind intervention --station worker \
    --reason "hand-fixed rounding"
$ apipe run-trace report --feature checkout
run trace: checkout
timeline:
    1 2026-11-17T09:00:00+00:00 [spec] event FEATURE_CREATED actor=controller
    2 2026-11-17T09:00:00+00:00 [spec] stage - -> DRAFT
    3 2026-11-17T10:30:00+00:00 [spec-verification] defect RUN_TRACE_NOTE found_at=qa-review ref=PR#9 recorded_by=operator reason=refund rule missing from requirements
    4 2026-11-17T10:31:00+00:00 [worker] intervention RUN_TRACE_NOTE recorded_by=operator reason=hand-fixed rounding
summary:
  interventions by station: worker=1
  defects by escaping station: spec-verification=1
  defects by where found: qa-review=1
  defects found late: 1
  refusals by code (QA reasons and notes): none
  controller refusals by code: none
  controller refusals by station: none
  failure attempts by classification: none
  gate results recorded: none
  unmapped event types: none
  structured QA findings by class: none
  structured QA findings by escaped_from: none
  structured QA findings by disposition: none
```

Reading it: the refund rule escaped spec verification and was found at QA review,
so the fix is to the spec-verification station (what it checks), not to the output.
