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
  - 4b2b3cd11383 src/agentic_pipeline/analytics/command.py
  - 4f357c2a65a6 src/agentic_pipeline/analytics/events.py
  - 3c8bf75f4710 src/agentic_pipeline/analytics/index.py
  - 782532127472 src/agentic_pipeline/analytics/metrics.py
  - b64576f796c2 src/agentic_pipeline/analytics/query.py
  - d4ff528447a7 src/agentic_pipeline/analytics/readers.py
fingerprint: sha256:3d2f61bb86153b4af9df6f4e762b9877aa420e32fe42697283866494ecb8be64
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
An unknown anchor, a bad time or a `--repo` that is not a directory exits 2. A
CSV export holds no source report, so it names on stderr every source that was
not read in full.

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

A row with `maybe_posted_as` ([review findings](review-findings.md)) may repeat
another finding. It is a **possible duplicate**: in no total, rate or pattern,
counted apart as `possible duplicates: N` (`possible_duplicates` in `--json`),
and `list --duplicates` shows these rows. `show` and `trace` name the finding it
may repeat.

## The event model

One record per recorded thing. `show` prints it, `export` writes all of them.

| Field | Meaning |
|---|---|
| `id` | from the source's own key, so a rebuild or another machine gives the same one (`finding:235.1.1`, `journal:<event_id>`, `refusal:<n>`); where that key holds a session or reservation id, a short hash of it (`ledger:<hash of session and line>`, `verification-run:<hash>`) |
| `at` | UTC; empty when the source has no time |
| `source` | `findings`, `controller`, `ledger` |
| `station` | the [run trace](run-trace.md) vocabulary; for a finding, the station that should have caught it |
| `found_at` | for a finding, the station that did, or `post-merge` |
| `kind` | `finding`, `review`, `repair`, `refusal`, `failure`, `attempt`, `verification`, `verification-request`, `ci`, `stop`, `approval`, `feature`, `release`, `intervention`, `note`, `spawn`, `edit`, `misuse`, and the controller's bookkeeping kinds; an event type the reader does not know is `event` |
| `key` | finding class, stop or refusal code, failure class |
| `severity`, `outcome` | as recorded |
| `feature`, `milestone`, `attempt`, `pr`, `commit`, `files` | as recorded |
| `run` | a short hash of the run or session id, so that equal ones read as equal; for a dataset row, the id of its verdict |
| `summary`, `evidence` | bounded text; a URL or where the record is (see below) |
| `attribution` | who placed it: `reviewer`, `person` or `derived` |
| `unit` | the sample: the PR, else the feature |
| `duplicate_of` | the finding a possible duplicate may repeat, else empty |
| `seconds`, `timed` | for an entry into a station whose exit is also recorded; a landing of a merge made by hand (`submitted_by_controller: false`) times no release |

Links are typed and directed (`belongs-to`, `found-in`, `repaired-by`,
`followed-by`) and come only from recorded facts: the same feature, milestone,
run, head or PR, or an explicit reference. A repair is linked to a finding only
when it cites that finding. A guess is not a link.

What followed a failed attempt is the next lease of its milestone in journal
order, whatever the clock did. An attempt recorded before its journal position
was stored is compared with the leases by time stamp.

No session, run, reservation or lease id is printed or exported. A case is
traced back through its `evidence`, which `show` prints: a URL; or the database
with the table and row (`journal_events seq 12`); or, for the activity ledger,
whose files are named after sessions, the place of the file
(`.apipe/runs: file 2 of 5 in name order, line 7`). The place is that of the
files at the time of the index. A UUID or a controller-made run, lease or
reservation id inside a text field or a file path of any source (controller,
dataset or ledger) is shown as `<id>`; a path keeps its shape
(`.apipe/scratch/<id>/note.md`), and `show` still leads to the row. The ids of
dataset findings and reviews, and `duplicate_of`, which names one, are the
dataset's own and are kept as written.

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
`not_recorded` names the columns that count nothing where the number is
unknown; the text output shows `-` there, and the rate of an unknown
`sent_back` is null. It is decided per column from the tables and files that
were read:

| Column | Records it | A 0 is shown when these were read |
|---|---|---|
| `entered`, `passed` | `journal_events` (and `failure_attempts` for `worker`, `verification_runs` for `milestone-verification`, `spec_verifications` for `spec-verification`); for `qa-review` also `verdicts.jsonl` | the journal and the side table; for `qa-review`, `verdicts.jsonl` is enough |
| `sent_back` | the same, and `refusals` | the same, and `refusals`; for `qa-review`, `verdicts.jsonl` is enough |
| `found_here`, `blamed`, `escaped` | `journal_events` and the dataset (`verdicts`, `raw`, `manual`, `later`, `recovered`, `labels`) | `journal_events`, or findings of the dataset with `labels.jsonl` (without labels: with `verdicts.jsonl` for `found_here` of `qa-review`, alone for `blamed` of `unknown`) |
| `repairs`, `interventions`, `time` | `journal_events` | `journal_events` |
| `stops` | `journal_events` and `refusals` (and `verification_runs` for `milestone-verification`); for `gate`, the activity ledger | all of them |

And in every case: **a 0 is unknown when one of the tables or files that record
the column was not read in full.** A count above zero is shown, and its source
is named `partial` with what was skipped. Not read in full is:

- a dataset file with a line that is not a JSON object, or that cannot be read;
- `verdicts.jsonl`, `raw.jsonl` or `labels.jsonl` absent from a dataset that has
  other files;
- a journal with a skipped row (one that is not as the controller writes it);
- a controller database that is unreadable or lacks the table, or that was
  given with `--db` and is missing; with several `--db`, one is enough;
- a ledger file or line that cannot be read.

These do not count as not read: `manual.jsonl`, `later.jsonl` or
`recovered.jsonl` being absent; a source that is wholly absent (no dataset
files, no database at the default place), which is named `missing` and leaves
the other sources to say what they record; reviews the harvest itself set aside
(`unparsed.jsonl`, `recovered-unmapped.jsonl`), which are named under
`skipped`; and a ledger tool call with nothing to analyse. A file or table that
was read and is empty counts as read.

`patterns` shows `-` instead of a total of 0 `patterns` or `not enough
evidence` (and names it in `not_recorded` of `--json`) when a dataset file,
`journal_events`, `refusals`, `failure_attempts`, `verification_runs` or the
ledger was not read in full. Every other count, such as those of `list`, counts
what was read; the sources printed with it say what was not.

`patterns` groups by station, kind and key and counts distinct units, so ten
findings on one PR are one sample. A pattern needs `--threshold` units (3) in
the window (`--days`, 30, or `--since`); the rest is listed as "not enough
evidence". `trend` compares with the period of the same length before.
`--mark-seen` stores the names under `.apipe/artifacts/analytics/`, and later
calls mark the others `new`. Findings without a label are in no pattern and are
counted apart (`without_label`). Refusal codes of this installation that no
record in the window carries are listed only when a refusals table was read,
and not when a journal row was skipped or a database (or its refusals table) was
not read.

A pattern names the three files with the most events, each counted by its exact
recorded path (`list --path`, repeatable; `--file` also matches the end of a
path). A path that does not say which file it is, a bare name or the end of
another recorded path, and that is no file of the repository, is counted apart
(`files_not_in_full`). So is every path with `<id>` in it: it stands for all
folders or files of that shape, so two session folders that each hold a
`note.md` are one such path, whose count is of the events naming either, and
never one of the counted files.

`--days` is from 1 to 36500; a window past the dates that exist exits 2.

A verification that is not recorded as finished is a stop only when its
reservation has run out or is gone. While the reservation is live it is
`verification_running`, and without a reservations table
`verification_not_finished`; neither is a stop.

## Time windows

`patterns` always has a window; `stations`, `list`, `export` and `trace` have one
with `--since` or `--until`. Each says when the newest case is and how many cases
lie outside the window (`window` in `--json`, with `newest`, `outside` and
`empty`; `export` says it on stderr, `trace` gives `outside_events`). When the
window holds nothing and the data does, the answer says so and names the
`--since`/`--until` that shows it, instead of zeros. `list --outside` returns the
dated cases outside the given window, `--pattern-cases` only what `patterns`
looks at.

## Names and paths

A controller database outside its default place appears by file name only, in
output, evidence and exports. A printed `list` command repeats `--repo` and
`--db` as given, except that a path that says where a home directory is becomes
`<repo>` or `<db>`: put your own value back. The reviewer of a controller review
is named only when it is a pipeline role (`qa-judge`, `spec-verifier`, ...,
`reviewer`), else "a person"; a role that a repository adds counts as a person.
The GitHub repository name in evidence URLs and sample units is public and stays.
Text a source holds, such as a note, is shown as it was written, apart from the
ids above.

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

Run on 24 December 2026 on the dataset committed with this command alone, without
a controller database or a ledger (1128 findings, 318 of them with a line in
`labels.jsonl`; the numbers grow with it). Lines are shortened with `...`. What
repeated:

```
$ apipe analytics patterns --since 2026-09-01 --until 2026-11-30
window 2026-09-01 to 2026-11-30; a pattern is at least 3 distinct PRs or features
newest case 2026-12-23; 626 cases are outside the window: apipe analytics list ...
patterns: 13
  worker finding other: 33 units (20%, n=164), 40 events, new (before 0), first seen 2026-11-14, last 2026-12-23
    blame placed by: reviewer 40
    units: apipe analytics list --station worker --kind finding --key other --since ... --distinct unit
  worker finding logic-bug: 31 units (19%, n=164), 59 events, ...
  worker finding missing-negative-test: 31 units (19%, n=164), 37 events, ...
  worker finding fail-open: 22 units (13%, n=164), 52 events, ...
```

`patterns` without options looks at the last 30 days. Where they hold nothing it
says so rather than "0 patterns":

```
$ apipe analytics patterns --until 2026-10-01
window 2026-09-02 to 2026-10-01; a pattern is at least 3 distinct PRs or features
no case between 2026-09-02 and 2026-10-01: the window is empty, the data is not
1123 cases are outside it, the newest of 2026-12-23; `--since 2026-10-19 --until 2026-12-23` shows them: apipe analytics list ...
5 cases have no recorded time and are in no window
```

Open a small group, scope creep:

```
$ apipe analytics list --station worker --kind finding --key scope-creep
3 cases
2026-10-19T11:33:08 [worker] finding scope-creep blocking sent-back  finding:120.9.1  ...
2026-10-19T11:37:02 [worker] finding scope-creep blocking sent-back  finding:120.10.1  ...
2026-11-16T08:31:26 [worker] finding scope-creep blocking sent-back  finding:235.1.1  The PR does not deliver what it states ...
    evidence: https://github.com/janne022/agentic-pipeline/pull/235#issuecomment-6911394047
```

One case, and its trail:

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
any time. Each command says how old it is and rebuilds it first when a source,
a package module that the readers use, or the life of a running verification
changed. A rebuild goes into a new file that replaces the old one, so two
refreshes at once or a killed one leave a usable index. Sources are opened
read-only and no record in them changes.

Two files are written outside `.apipe/artifacts/analytics/`:

- `.apipe/artifacts/.gitignore` holding `*`, when there is none.
- `controller.db-wal` and `controller.db-shm` beside a controller database in
  WAL mode that no process has open. SQLite makes them to read such a database,
  also read-only, and a read-only connection leaves them there. The one way
  around them, opening the file as immutable, would read a half-written database
  if a run started writing, so it is not used.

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
