---
doc_id: analytics
kind: feature
title: "apipe analytics: station numbers you can open and trace back"
status: current
covers:
  - src/agentic_pipeline/analytics/command.py
  - src/agentic_pipeline/analytics/events.py
  - src/agentic_pipeline/analytics/index.py
  - src/agentic_pipeline/analytics/metrics.py
  - src/agentic_pipeline/analytics/query.py
  - src/agentic_pipeline/analytics/readers.py
file_hashes:
  - f3b9c6d1c777 src/agentic_pipeline/analytics/command.py
  - d353fe2e0e7c src/agentic_pipeline/analytics/events.py
  - 05a39217e100 src/agentic_pipeline/analytics/index.py
  - 7ddfed5d5b27 src/agentic_pipeline/analytics/metrics.py
  - cd0bcfce66de src/agentic_pipeline/analytics/query.py
  - fc5fd47bccf1 src/agentic_pipeline/analytics/readers.py
fingerprint: sha256:770793eabc8a52014416fd96db2e38092268bd699da98db66ff36fab180e9d11
---

# apipe analytics

Part of the learning loop (#831, epic #834). `NORTH-STAR.md`: when an output is
wrong, name the station that let it through and fix the station. This command
says how each station does, what repeats, which cases are behind a number and
where one case came from. It is plain code: no agent, no network, and it writes
none of the records it reads.

| Question | Command |
|---|---|
| How is each station doing? | `apipe analytics stations` |
| What keeps going wrong? | `apipe analytics patterns` |
| Which cases are behind a number? | `apipe analytics list <the printed options>` |
| Everything about one case | `apipe analytics show <event>` |
| Where did it come from, what happened after? | `apipe analytics trace <event, PR, feature, commit or file>` |
| The data itself | `apipe analytics export [--format csv\|json] [--out FILE]` |
| Rebuild the index | `apipe analytics refresh` |

Every command takes `--repo`, `--db` (repeatable, default
`.apipe/artifacts/pipeline-v2/controller.db`), `--since`, `--until` and
`--json`. A time is a date, a timestamp or `<days>d`; a date as `--until`
includes that day. With no source at all the answer is `no data yet`, exit 0.
An unknown anchor, a bad time or a `--repo` that is not a directory exits 2.

## Sources

| Source | Read from | Gives |
|---|---|---|
| `findings` | `data/review-findings/` (`raw`, `manual`, `later`, `recovered`, `verdicts`, `labels`) | reviews and findings ([review findings](review-findings.md)) |
| `controller` | the controller database: journal, refusals, failure attempts, spec verdicts, verification runs | stations, timing, repairs, notes ([run trace](run-trace.md)) |
| `ledger` | `.apipe/runs/*.jsonl` | guard refusals, spawns, edits, tool misuse ([activity ledger](activity-ledger.md)) |

Every command prints, and `--json` carries under `sources`, what each reader
read, what it skipped and why, with the status `ok`, `partial`, `missing` or
`unreadable`. The numbers there count rows of the named file or table, not
cases: open them in that file. A database of an older version is read as far as
its tables go and is named `partial`. `later.jsonl` and `recovered.jsonl` may be
absent.

A finding is labelled by its line in `labels.jsonl`, else by the `structured`
block in its own row, else not at all: station `unknown`, key `unlabelled`.

## The event model

One record per recorded thing. `show` prints it, `export` writes all of them.

| Field | Meaning |
|---|---|
| `id` | from the source's own key, so a rebuild gives the same one (`finding:235.1.1`, `journal:<event_id>`, `refusal:<n>`, `ledger:<session>:<line>`) |
| `at` | UTC; empty when the source has no time |
| `source` | `findings`, `controller`, `ledger` |
| `station` | the [run trace](run-trace.md) vocabulary; for a finding, the station that should have caught it |
| `found_at` | for a finding, the station that did, or `post-merge` |
| `kind` | `finding`, `review`, `repair`, `refusal`, `failure`, `attempt`, `verification`, `verification-request`, `ci`, `stop`, `approval`, `feature`, `release`, `intervention`, `note`, `spawn`, `edit`, `misuse`, and the controller's bookkeeping kinds; an event type the reader does not know is `event` |
| `key` | finding class, stop or refusal code, failure class |
| `severity`, `outcome` | as recorded |
| `feature`, `milestone`, `attempt`, `run`, `pr`, `commit`, `files` | as recorded |
| `summary`, `evidence` | bounded text; a URL or the source row |
| `attribution` | who placed it: `reviewer`, `person` or `derived` |
| `unit` | the sample: the PR, else the feature |
| `seconds`, `timed` | for an entry into a station whose exit is also recorded |

Links are typed and directed (`belongs-to`, `found-in`, `repaired-by`,
`followed-by`) and come only from recorded facts: the same feature, milestone,
run, head or PR, or an explicit reference. A repair is linked to a finding only
when it cites that finding. A guess is not a link.

`trace` reads each link from the case above it. Where it goes against the stored
direction it says the inverse: `follows`, `repairs`, `contains`, `found`.

## Numbers and how to open them

In `--json` (`version` 1) every count is `{"count": N, "list": "apipe analytics
list ..."}`, and that command returns exactly N cases. A rate is `{"share": x,
"n": {count, list}}`. In the text output the command is printed under the
number. A case links to its `evidence`.

`stations` rows are in pipeline order. `entered`, `passed` and `sent_back` are
distinct items (a PR or feature, or one milestone of it); one item can be in
both `passed` and `sent_back`. `blamed` counts the findings placed at the
station, `escaped` those of them found later in the pipeline, `found_here` the
findings this station detected. `time` is median and 90th percentile and exists
only where the journal has both ends. A finding found after the merge is in no
station's `found_here`; it is in `escaped_found_at` as `post-merge`.
`not_recorded` names the columns where 0 means that nothing records it; the text
output shows `-` there.

`patterns` groups by station, kind and key and counts distinct units, so ten
findings on one PR are one sample. A pattern needs `--threshold` units (3) in
the window (`--days`, 30, or `--since`); the rest is listed as "not enough
evidence". `trend` compares with the period of the same length before.
`--mark-seen` stores the names under `.apipe/artifacts/analytics/`, and later
calls mark the others `new`. Findings without a label are in no pattern and are
counted apart (`without_label`). Refusal codes of this installation that no
record in the window carries are listed only when a refusals table was read.

## Who placed the blame

`stations` (`blamed_by_attribution`, `escaped_by_attribution`), `patterns`
(`attribution`) and `show` say who put a finding on its station. `reviewer` is
one reading by one reviewer that no second reader checked; `person` is a note or
a hand-written finding; `derived` is what follows from a recorded event, and it
is all an unlabelled finding has.

**Until 23 December 2026 reviewers named the worker nearly always.** Since then
they are asked to name the station that should have caught the finding first. A
large worker number from before that date is partly this default, and station
shares must not be compared across it: the split changes without any change in
the line.

## Worked example

On the committed dataset of 318 labelled findings. What repeated:

```
$ apipe analytics patterns --since 2026-09-01 --until 2026-11-30
window 2026-09-01 to 2026-12-01; a pattern is at least 3 distinct PRs or features
patterns: 12
  worker finding logic-bug: 31 units (36%, n=87), 59 events, new (before 0), seen 2026-11-14 to 2026-11-16
    blame placed by: reviewer 59
    units: apipe analytics list --station worker --kind finding --key logic-bug --since ... --distinct unit
```

Open a small one, scope creep:

```
$ apipe analytics list --station worker --kind finding --key scope-creep
3 cases
2026-11-16T08:31:26 [worker] finding scope-creep blocking sent-back  finding:235.1.1  The PR does not deliver what it states ...
    evidence: https://github.com/janne022/agentic-pipeline/pull/235#issuecomment-6911394047
```

(the two other cases are on PR #120). One case, and its trail:

```
$ apipe analytics trace finding:235.1.1
came from:
  found-in: 2026-11-16T08:31:26 [qa-review] review request_changes sent-back  review:235.1
happened after:
  followed-by: 2026-11-16T09:43:05 [qa-review] review approve passed  review:235.2
```

`show finding:235.1.1` adds the class, the commit, the evidence URL and `blame
placed by`. `followed-by` means the next review of that PR, not a proven repair.
With a controller database the trail goes back through verification, worker
attempt, contract and feature, and forward to the recorded repair.

## The index

`.apipe/artifacts/analytics/index.db` is derived and git-ignored; delete it at
any time. Each command says how old it is and rebuilds it first when a source or
the analytics code changed. A rebuild goes into a new file that replaces the old
one, so two refreshes at once or a killed one leave a usable index. Sources are
opened read-only.

Measured on 23 December 2026 (Windows 11 desktop), 50,000 journal events:
`refresh` 4.7 s, `stations` 4.7 s, `patterns` 2.3 s, `trace` of a feature 1.8 s,
`list` 1.7 s. A test holds each under 60 s. On the 1120-finding dataset each
command takes about 1 to 2 s.

Text from a source is data: control characters are removed, lengths bounded, and
a CSV cell that starts with `=`, `+`, `-` or `@` gets a leading `'`. No command
text or prompt is read into the index.

## What cannot be answered yet

| Question | Recording that is missing |
|---|---|
| Which gate never fired, and what did a gate stop? | gate results |
| Which guard rule never fired? | a list of the guard's rule ids to compare the ledger with |
| Which PR or feature caused a guard refusal, a tool misuse or an edit? | the branch or PR on activity ledger lines (they are in no pattern) |
| Which commit repaired a finding of an interactive review? | the cited finding ids with the repair commit, outside the controller |
| Which ticket, contract, milestone or worker attempt produced a dataset finding? | a controller or belt run for that PR |
| Which model or route built the defective change? | the model on the attempt (routing events are kept, not joined to attempts) |
| How long did a PR take at each station? | start and end times outside the controller journal |
| What broke after merge? | a CI failure on `main` tied to the PR that caused it; today only hand-written findings and notes |
| Was the blame right? | a second reading or an owner correction per finding |
| What did a station or a defect cost? | tokens or cost per attempt (#727) |
| Did a station fix work? | #833 |

One limit of the joins: a review recorded both in a controller database and in a
harvested PR comment appears twice as events. It is still one unit. Use
`--source` to see one side.

## Verification

```
uv run pytest tests/test_analytics_*.py tests/v2/test_analytics_feature.py -q
```
