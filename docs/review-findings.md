---
doc_id: review-findings
kind: feature
title: "Review findings: schema, harvest and first pattern report"
status: current
covers:
  - src/agentic_pipeline/review_findings.py
  - scripts/harvest_review_findings.py
  - scripts/import_recovered_findings.py
file_hashes:
  - b0156ebe2863 scripts/harvest_review_findings.py
  - 999e019c51b8 scripts/import_recovered_findings.py
  - 4d0fd4f236f4 src/agentic_pipeline/review_findings.py
fingerprint: sha256:cf3af7c0203e464c164389e9b32467ca9efa12265e97aff78c5b6b9ee451684a
---

# Review findings: schema, harvest and first pattern report

Part of #265 (Phase 0e). Source framing: `NORTH-STAR.md` (#268): when an output
is wrong, name the station that let it through and fix the station.

**What this is.** A structured, committed dataset of the qa-judge review record
of this repository: PRs #120 to #268 harvested from PR comments with one-time
labels, later PRs harvested without them, findings recovered from the session
log (#830), and two pattern reports.

**What it is not.** It is development-of-this-repo data, not trial data. The
labels are one reviewer's judgment (the session that built this dataset), made
once, from the review text alone. They were not cross-checked by a second
labeller. Treat the counts as a hypothesis generator for station fixes, not as
a measurement. Advisory findings in particular are mostly reviewer notes, not
confirmed defects.

## Files

| File | Content | Produced by |
|---|---|---|
| `data/review-findings/verdicts.jsonl` | one line per qa-judge verdict comment: `id` (`<pr>.<ordinal>`), `pr`, `ordinal`, `round`, `head` (first 12 hex chars), `verdict`, `url`, `created_at`, `n_findings`, `findings_block` | harvest |
| `data/review-findings/raw.jsonl` | one line per labelled finding: `id` (`<pr>.<ordinal>.<index>`), `pr`, `verdict`, `round`, `index`, `severity`, `text` (capped at 480 chars; the comment `url` has the full text), `refs` (file:line), `url` | harvest |
| `data/review-findings/later.jsonl` | the same shape, for harvested findings without a line in `labels.jsonl` (PRs after #268, and late ones on #266 and #267); one with a `structured` block carries its own label | harvest |
| `data/review-findings/followups.jsonl` | issue comments "Follow-ups from the qa-judge review of #N", with their items (cross-check) | harvest |
| `data/review-findings/unparsed.jsonl` | verdicts the parser could not read a blocking finding from | harvest |
| `data/review-findings/manual.jsonl` | findings that are not in a verdict comment (CI-caught breakages on main) | hand-written |
| `data/review-findings/labels.jsonl` | label per finding id | one-time labelling pass |
| `data/review-findings/recovered.jsonl` | findings recovered from the session log: `id` (`<pr>.s<head12>.<index>`), `source: "session-log"`, `head` (first 12 hex chars), `reviewed_on`, `round`, `verdict` and `url` (of the head's verdict comment), `structured` (the reviewer's finding) and, for evidence without a line number, `other_evidence` | import |
| `data/review-findings/recovered-unmapped.jsonl` | recovered reviews whose head belongs to no single PR (head, date, count; no text) | import |

**Reading the dataset** (`apipe findings report` and #831):

- Findings are the rows of `raw.jsonl`, `manual.jsonl`, `later.jsonl` and
  `recovered.jsonl`. Read all four. They share `id`, `pr`, `severity`, `text` and
  `refs`. The other files hold no findings: `verdicts.jsonl` (reviews),
  `followups.jsonl`, `unparsed.jsonl`, `recovered-unmapped.jsonl` and
  `labels.jsonl`.
- A finding's label is its line in `labels.jsonl` (all of `raw.jsonl` and
  `manual.jsonl`); else its `structured` block (all of `recovered.jsonl`, part of
  `later.jsonl`); else it has none.
- `id` is unique across the four files, and a test checks it:
  `<pr>.<ordinal>.<index>` (`raw` or `later`, never both),
  `<pr>.s<head12>.<index>` (`recovered`), `manual.<n>`. `structured.id` (`F1`) is
  unique only within one review; do not join on it. A change to the parser can
  move `ordinal` and `index`.

`raw.jsonl` stays apart from `later.jsonl` because every finding in it has a label
in `labels.jsonl`, and a test keeps it so.

Labels are kept apart from raw data so they can be revised without a re-harvest.
The text is copied from this repository's public PR and issue comments only.

## Posting a verdict (#830)

```
apipe findings comment --report-file <path|-> --head <40-hex PR head> --out <comment.md>
gh pr comment <n> --body-file <comment.md>
```

The command writes the comment: verdict, full head, the rest of the report as it
is and the `json findings` block unchanged (line endings become LF). It posts
nothing. It exits 2 and writes nothing for a report without exactly one valid
block (`[]` is valid), with no `VERDICT:` line or contradicting ones, a verdict
the block contradicts, a `HEAD:` that is not `--head`, or a comment over
GitHub's 65536 characters. A `VERDICT:` or `HEAD:` line of another value counts
too behind a list marker, a table cell, a quote or emphasis, because `pr_state`
reads such lines. It sits under `apipe findings` because it uses that
module's parser and vocabulary; `controller record-review` writes a controller
database and needs one.

## Recovered findings (#830)

Between 30 November and 23 December 2026 verdict comments were summaries without
the block. 476 findings the reviewers had written were extracted from the
session log (a head reviewed twice counts once, the last review; the extraction
skipped 10 matches that were not valid JSON). A recount finds four distinct texts
among such matches: a line of code, the format template and two line-numbered
copies of blocks whose findings are in `later.jsonl`. The import
(`python scripts/import_recovered_findings.py --rows .. --comments .. --prs ..`)
left out 41 that a posted block of their head holds, which the harvest already
reads, and wrote 435 from 154 reviews on 107 PRs. Every head mapped to a PR. 8
findings have no round: no verdict comment or findings heading names the head.
Evidence without a line number is not valid in the schema, so it is moved to
`other_evidence` (25 findings), not dropped. A head recovered here replaces the
heuristic reading of its summary comment (`findings_block: "recovered"`), so that
comment is not counted beside the rows.

A recovered finding is left out only when a posted block of its PR and head (full
or shortened) has a finding with the same id, severity, class, `escaped_from` and
`file:line` evidence. The summary is not compared: it was often reworded when
posted. If the id is there with other values, or the values and evidence are there
under another id, the row is kept with `maybe_posted_as` naming that finding and
both scripts count it as ambiguous; no row carries it today. The weak point: a
block posted with its findings renumbered, where one that moved onto a left-out
finding's id also has its labels and evidence, hides that finding. All 44
recovered findings of the nine heads with a posted block were also compared by
hand: 41 are in the block and 3 are not (#575 F5, #577 F5, #580 F4).

A row whose text a diff gate rightly matches carries a hand-added `gate_note` with
the allow marker; the import keeps it. The harvest applies the same rule when a
block is posted later. Recovered rows cite their verdict's `id`, so after a parser
change that moves ordinals, run the import again (a test fails until then).

## Schema (also the 0d schema qa-judge emits going forward)

A finding, as labelled:

| Field | Values |
|---|---|
| `id` | stable id |
| `severity` | `blocking` or `advisory` |
| `class` | `spec-gap`, `spec-ambiguity`, `missing-negative-test`, `test-weakening`, `logic-bug`, `integration-regression`, `security`, `fail-open`, `docs-drift`, `tooling-infra`, `scope-creep`, `other` |
| `escaped_from` | the station that should have caught it |
| `found_at` | the station that found it |
| `disposition` | `sent-back`, `follow-up`, `owner-decision`, `repaired-in-qa`, and for the harvest only `not-actioned` (advisory text with no issue logged) |
| `rationale` | one line |
| `post_merge` | optional bool: found by CI on main after merge |
| evidence | `file:line` refs, taken from the text |

Stations (the run-trace vocabulary of PR #267): `spec`, `product-direction`,
`planner-contract`, `spec-verification`, `worker`, `milestone-verification`,
`ci`, `qa-review`, `release`, `gate` or `gate:<name>`, `pipeline-tooling`. The list and
`valid_station` are imported from `agentic_pipeline.run_trace`. Pipeline order for "found late" is spec,
product-direction, planner-contract, spec-verification, worker, gate,
milestone-verification, ci, qa-review, release. `pipeline-tooling` is unordered.
A finding is "found late" when `escaped_from` comes before `found_at` in that
order, or when `post_merge` is true.

Label rules used in this pass:

- `disposition` is derived: blocking is `sent-back`; advisory is `follow-up`
  when an issue comment for that PR logged follow-ups, else `not-actioned`.
  One override: the unauthenticated verifier/planner name note on #250 is
  `owner-decision` (owner decision D1). No finding is `repaired-in-qa`: qa-judge
  does not repair today.
- `found_at` is `qa-review` for everything harvested from a verdict. The two
  hand-added CI breakages use `ci` with `post_merge`.
- `escaped_from` is `worker` unless the text says the requirement itself was
  unclear (`spec`, `planner-contract`). "Pre-existing" gaps are labelled by
  what would have prevented them, which is again usually the worker.

The validator (`agentic_pipeline.review_findings.validate_label`) rejects an
unknown class, station or disposition, and a label for an unknown finding.

## Structured findings from qa-judge (#270)

From #270 on, `qa-judge` ends every verdict with a fenced block whose info
string is `json findings`: a list of findings with `id`, `severity`, `class`,
`escaped_from`, `found_at`, `disposition`, `summary` and `evidence` (list of
`file:line`). It uses the vocabularies above. `[]` is allowed. An optional
`level` (#477) states the strongest evidence behind the finding: `said`, `line`,
`reasoned`, `ran` or `reproduced`; it sits on the finding, the evidence items stay
`file:line` strings. An unknown value is rejected; a missing one is valid and the
report counts it as `unknown`. The report prints the share of findings at `ran`
or above (`evidence_levels` in `--json`). The role text is
`src/agentic_pipeline/agent_roles_data/qa-judge.md`; `.claude/agents/qa-judge.md`
is rendered from it (`python -m agentic_pipeline.agent_roles`).

- `review_findings.validate_finding` / `validate_findings` check the schema;
  `parse_verdict_block(text)` returns `(findings, block_present)` and raises
  `FindingsError` on invalid JSON or schema; `parse_verdict_findings` returns just
  the list (`[]` when the block is missing).
- The harvest prefers the block and falls back to the heuristic parser for old
  comments. Each verdict row gets `findings_block`: `present`, `missing` or
  `invalid` (invalid is also listed in `unparsed.jsonl`); the script prints the counts.
- `record_review_verdict(defects=...)` and `record_repair(defects=...)` validate
  dict entries that carry any schema key and refuse an unknown class, station,
  severity or disposition with `invalid_finding`. Strings and legacy dicts
  (`defect_id`, `description`) are accepted unchanged. Entries are stored as given in the journal.
- `apipe controller record-review --report-file <path|->` takes the final `qa-judge`
  message and records its HEAD, verdict and `json findings` entries (unchanged, in
  order, advisory ones included) without retyping. The report must pass
  `apipe ticket check-report --role qa-judge` and carry exactly one `json findings`
  block (`[]` is a block). `APPROVE` maps to `APPROVED`, `REQUEST_CHANGES` to
  `DEFECTS_FOUND`, `CANNOT_JUDGE` to `INCONCLUSIVE`. Save the reviewer's final
  message as it is, with no heading or note of your own; the part before the block is
  capped at 3000 bytes by `check-report`, and nothing may follow the block. It is
  refused, before the
  database is opened, for an unreadable, non-UTF-8 or over 1 MiB report, a missing
  or doubled block, a block with duplicate keys or nested too deeply, `APPROVE` with a
  blocking finding not `repaired-in-qa`, `REQUEST_CHANGES` without a blocking finding,
  a FINDINGS section whose number of `[blocking]` lines differs from the block's
  blocking findings (only a `repaired-in-qa` finding may be left out of the text, so
  an `APPROVE` with a `[blocking]` line needs a `repaired-in-qa` blocking finding for
  it), and `--verdict` or `--defects-json`
  next to it; `--head-sha` must equal the report's HEAD. All other rules of
  `record_review_verdict` apply, and `--print-payload` prints the bytes that the
  same values by hand print. A finding's `id` can be cited with `record-repair --cited-defect`.
- A `REPAIR_RECORDED` event holds the paths the controller read from git and
  `diff_sha256`, the sha256 of the real diff (#384). Events from before that change have
  the claimed `affected_paths` and no `diff_sha256`; readers treat the field as optional.
- `apipe findings report --from-controller --db <path>` aggregates the stored
  structured defects with the same report code (`pr` is the feature id there).
  `apipe run-trace report` lists them per feature with class, `escaped_from`
  and disposition, and counts them in the summary.

## Re-running

```
python scripts/harvest_review_findings.py                    # needs gh auth, read-only
python scripts/harvest_review_findings.py --offline comments.jsonl   # no network
python scripts/harvest_review_findings.py --missing-since 2026-12-24 # verdicts without a block; exit 1 if any
apipe findings report [--json] [--data data/review-findings]
```

The harvest calls `gh api --paginate repos/<repo>/issues/comments` (it never
writes to GitHub), keeps comments on PRs `--min-pr` to `--max-pr` (default 269
and later beside a `labels.jsonl`, else 120) with a `VERDICT:` line or a qa-judge verdict heading, and rewrites
the harvest files deterministically (ordered by PR, then comment time). Rows of
PRs outside the range are kept as they are, so the labelled range does not
change; unlabelled findings go to `later.jsonl`. The parser tolerates the
formats seen so far (`## qa-judge (Sonnet), round N (<sha>): VERDICT`,
`## Independent review, round N: VERDICT at <sha>`, `**[blocking] ...**`,
`Blocking: none.` plus inline `Follow-ups: a; b`, single-line verdicts, and
`VERDICT:` and `HEAD:` lines after the findings block, as on #828 and #836).
`CANNOT_JUDGE` counts as a verdict when the comment has a block. A block that
fails the schema is listed in `unparsed.jsonl`; where its entries have a
`summary` or `title`, they are taken as findings without labels. A
`REQUEST_CHANGES` with no blocking finding is listed in `unparsed.jsonl`. Finding
ids depend on parse order: after a re-harvest that changes the parser, re-check
`labels.jsonl` (`apipe findings report` refuses a label for a missing id).

## First pattern report (harvest of 2026-11-17)

Dataset: 139 verdict comments on 93 PRs, 316 findings from comments plus 2 hand-added
CI-caught breakages = 318 labelled findings (37 blocking, 281 advisory). 26
issue follow-up comments were harvested as a cross-check; 1 verdict is
unparsed (#154 round 3, `REQUEST_CHANGES` with "no blocking findings"). The
oldest verdicts (#120 to #126, October format) are free text and yield coarse
findings; #120 alone has 12 verdicts of receipt-only churn.

| Class | Total | Blocking | Advisory |
|---|---|---|---|
| logic-bug | 59 | 6 | 53 |
| fail-open | 50 | 13 | 37 |
| missing-negative-test | 36 | 0 | 36 |
| other | 34 | 0 | 34 |
| tooling-infra | 34 | 3 | 31 |
| docs-drift | 32 | 4 | 28 |
| security | 25 | 4 | 21 |
| spec-gap | 18 | 2 | 16 |
| spec-ambiguity | 14 | 0 | 14 |
| test-weakening | 8 | 0 | 8 |
| integration-regression | 5 | 2 | 3 |
| scope-creep | 3 | 3 | 0 |

Escaped from: worker 297, planner-contract 14, spec 5, pipeline-tooling 1,
qa-review 1. Almost every finding is "found late" by the order above, because
qa-review is the only detecting station in this record; the informative cut is
which station a finding points at, not the late count. Rounds: 81 of 93 PRs
(87.1%) were approved in round 1; 6 needed 2 rounds, 3 needed 3, one 4, and #177
needed 10.

### Observations and suggested station fixes

1. **Fail-open checks escaped from the worker: 50 findings on 21 PRs, 13
   blocking.** 11 of the 13 blocking ones are the guard parser rewrite #177
   (10 rounds, each round found another bypass spelling); the others are #240
   (a non-bool `requires_product_direction` accepted, so the gate never fires)
   and #262 (a later infra row hides an earlier open oracle decision).
   Station: `worker`, and `planner-contract` for not listing the bad inputs.
   Fix: the contract for any refusal or gate lists the hostile inputs (wrong
   type, newest-versus-older row, replay, duplicate), each with a negative test
   row; for a security-sensitive parser, run the differential probe against
   `origin/main` from round 1 (what qa-judge did in #177 rounds 5 to 10).
2. **Missing negative tests: 36 findings on 30 PRs, none blocking.** qa-judge
   notices them every time and, under the merge bar, never blocks. They escape
   from the worker. Fix: a check that each new refusal code or `raise` in the
   diff has a test that triggers it (a gate, not a reviewer note), so they stop
   being advisory repeats. Evidence this is cheap to miss: #240 had the
   contract-level flag tested and the milestone-level flag not.
3. **Scope creep is always blocking and always caught at review (3 findings:
   #120 twice, #235).** The worker changed files outside the card. Station:
   `worker` (and `planner-contract` for not stating allowed paths). Fix: a diff
   versus contract-paths check at lease or checkpoint time, so it is refused
   before QA. The protected-set work of #236 is the nearest existing part.
4. **Spec gaps and ambiguities: 32 findings on 24 PRs, all but 2 advisory;
   19 point at `spec` or `planner-contract`.** Typical: replay and stale-state
   semantics unstated (#155, #163, #165), contract versus milestone precedence
   (#240), board uses recorded head (#253). Fix: spec-verification asks a fixed
   question set (replay, stale input, unauthenticated actor, precedence) of
   each contract and records the answer.
5. **The same unauthenticated-actor note recurs on 4 PRs (#160, #250, #262,
   #263).** It is a known owner decision (D1), reported again each time.
   Fix: record it once as an accepted decision and teach qa-judge to cite it
   instead of re-reporting (less noise in the dataset and in reviews).
6. **Security parsers regress when changed: 4 blocking security findings, 3 of
   them regressions versus main (#185 vendored path parsing, #215 and #230
   redaction).** Fix: for any change to a redaction, path or token parser the
   worker adds a regression corpus (strings main handled) before editing.
7. **Two CI-caught breakages on main were not seen by review.** Main went red
   after #232 and #233 landed (each green alone; fixed by #238), and after #248
   (graph node cap sized to the exact count; fixed by #258). Station:
   `qa-review` and `worker`, found at `ci` post-merge. Fix: run CI on the merge
   result before merge (rebase or merge queue), and derive caps from counts with
   headroom instead of a literal.

Caveats: one labeller; labels set from text only; October-format verdicts are
coarser; the parser misses some findings and is the only source for ids; counts
are findings, not defects, and one defect can appear in several rounds.

## Second pattern report (whole dataset, 2026-12-23)

Dataset: 672 verdicts on 405 PRs and 1128 findings, of which 833 carry a label
(318 from the November pass, 515 from the reviewer's own block) and 295 do not
(comments after #268 without a valid block and without a recovered review). The
counts below are over the 833 labelled findings (100 blocking, 733 advisory).

The ten most repeated (escaped_from, class) groups, by distinct PR:

| Station | Class | PRs | Findings |
|---|---|---|---|
| worker | other | 101 | 137 |
| worker | docs-drift | 75 | 117 |
| worker | logic-bug | 68 | 127 |
| worker | missing-negative-test | 67 | 78 |
| worker | fail-open | 45 | 86 |
| worker | integration-regression | 31 | 38 |
| worker | tooling-infra | 29 | 42 |
| worker | spec-gap | 28 | 32 |
| worker | security | 20 | 30 |
| spec | other | 16 | 17 |

Blocking findings by class: integration-regression 30, fail-open 21, logic-bug
17, docs-drift 15, security 6, tooling-infra 4, scope-creep 3, spec-gap 3,
test-weakening 1. The most repeated blocking groups by distinct PR are
worker/integration-regression (24), worker/logic-bug (13), worker/fail-open
(10) and worker/docs-drift (8). `belt.py` is the file cited on most PRs (25).
The November list is led by the same station; regressions against `main` have
moved from 2 blocking findings to 30.

Limits:

- The labels are the reviewers' own (and, up to #268, one labeller's). No second
  reader checked them.
- Attribution to the worker is possibly by default. Until 23 December 2026
  reviewers named the worker for nearly every finding (all 58 recovered blocking
  findings do). Since then they are asked to name the station that should have
  caught it first. The split between stations therefore changes on that date
  without any change in the line; do not compare stations across it. On the first
  two verdicts posted after it (#828, #836), 4 of 11 findings name another station.
- `other` is the largest class (173, all advisory): the vocabulary does not fit
  much of what reviewers note.
- A recovered review with an empty list leaves no row, so its summary comment is
  still read heuristically.
- Counts are findings, not defects: one defect can appear in several rounds. The
  data gives no evidence levels.
