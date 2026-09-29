---
key: improvement-loop
status: proposed
decided_by: janne
decided_at: 2026-09-29
scope: "*"
supersedes: none
evidence:
  - "38 merged PRs on janne022/hermes-pipeline as of 2026-09-29, 25 of them in the four days before (gh pr list --state merged --limit 100)"
  - "docs/decisions/ was empty before this record, so no revisit condition was stored anywhere in the tree"
  - "src/hermes_pipeline/decisions.py:229 already parses '## Revisit when' into revisit_when; :306 already answers scope_matches(scope, path) -- the join has no caller"
  - "6 ponytail: markers exist on main (src/hermes_pipeline/impact.py:627, secrets.py:68, mergereview.py:150, plugins/pipeline-guard/__init__.py:463,485, .hermes/pipeline/secrets.py:68) and a naive repo-wide grep also hits tests/fixtures/verdict_comments.json:10, a review comment that merely quotes one"
  - "kanban t_096f55ec (this spike: trigger selection); kanban t_e6ed72f9 (sibling: unit of iteration, owns the stub-vs-usable question)"
---

# The improvement loop: a landed change re-opens only the conditions someone wrote down

## Decision

**One trigger class, three sources that already exist in this tree, one advisory command, one
merge-time step, at most one card per landing.**

The trigger is NOT the change. The trigger is a reconsideration condition that was authored
**before** the change, by the person who accepted the trade-off, scoped to something the change
touched:

1. a decision record whose `scope:` covers a changed path and whose `## Revisit when` clause is
   non-empty (this is the store the ask's list of candidate triggers did not know existed);
2. a `ponytail:` marker whose own line the diff touches — the ceiling is being reached on the line
   that named it;
3. a dependency record under `.hermes/deps/` for a package that the diff's manifest or lockfile
   change names.

`hpipe revisit --repo . --since <ref>` performs that join offline — no network, no graph snapshot —
prints the hits, and writes `.hermes/artifacts/last-revisit.json`. It is advisory by construction:
exit 0 for `hit` and for `none`, exit 2 only when the diff cannot be obtained, never in
`plan_gates`, never named by `ci.required_checks`.

The planner runs it after a landing and turns **at most one** hit into a card. Zero hits means zero
cards and that is the expected outcome, not a miss. A hit whose answer is "the condition is still
satisfied" completes its card with the reason recorded — a countable outcome, and one the
measurement below counts separately from a hit that produced a change.

Deferred, each with the condition that would revive it: the impact-closure width as a card trigger,
pattern recurrence, external signal (bug report / review finding / flaky test), the `orphans` queue
as a source, and any promotion of this command to a blocking gate. See *Rejected because*.

**What janne must decide** — this record stays `proposed` until he says which:

- **accept**, and the next card builds `hpipe revisit` (one module, one CLI row, one test file);
- **accept without the dependency source** (sources 1 and 2 only: the two authored condition stores);
- **reject**, and the pipeline stays additive — the board keeps accumulating features and never
  re-opens one.

Nothing is built before this record is `accepted`. House rule: a decision the user did not make is
`proposed`.

## Why

The pipeline is intake → spec → build → review → merge, and nothing in it revisits a shipped thing.
Measured on 2026-09-29: 38 merged PRs, 25 of them in the preceding four days. No card in that
history asks what an earlier landing made obsolete, and the board's own record of a landing is a
status flip (`tasks.result` is empty), so a landed change leaves no question behind it. A loop that
only adds is how a system accumulates features and never improves.

**Trigger selection is the whole design problem.** The ask's framing — "after any landed change, ask
what else could be improved" — fails it, and the failure is cheap to state: every PR already
triggers a review, so "a change happened" is a review queue with extra steps, and a review queue
emits comments a reader learns to skip. Noise the team learns to ignore is worse than no loop.

The class of trigger that is *not* noise is a condition somebody wrote down before the change, on
the record, with a scope. It is an IOU, not a suspicion: the author of the trade-off named the
circumstance under which it should be re-examined. That inverts the ask usefully — the loop does not
ask "what changed", it asks **"which recorded questions does this change land on?"** — and it makes
false positives explainable by construction: a hit is wrong only when the condition was written
badly, never because the system guessed.

Two of the three sources already exist and are already parsed:

- `src/hermes_pipeline/decisions.py` stores `scope:` in frontmatter and parses the `## Revisit when`
  section into `revisit_when` (`:28`, `:65`, `:229`), and `scope_matches()` (`:306`) already answers
  "does this path fall under this record". The join is implemented and has no caller.
- the `ponytail:` marker convention writes a ceiling and its upgrade trigger into one comment line,
  and the `ponytail-debt` skill already owns the scan rule (`(#|//) ?ponytail:`), including the rule
  that the comment prefix is what keeps prose *about* the convention out of the ledger.
- `src/hermes_pipeline/depsscan.py` plus `.hermes/deps/<slug>.json` already hold a decided package's
  popularity state and advisory headline, verified offline by `hpipe deps scan`.

So the missing piece is not a detector. It is one consumer.

## The five candidate classes, evaluated

The ask named five. Each is evaluated below on the five facts it asked for: the mechanical signal,
the expected false-positive rate and why, the unit of work it emits, what "done" means for that
unit, and the cost when it is wrong.

### 0. The class the list misses: `## Revisit when` on a decision record

- **signal**: exists. `load_decisions()` reads every `docs/decisions/*.md`; `scope_matches(scope,
  path)` (`decisions.py:306`) tests a changed path against a record's `scope:`; the condition text
  is on the record (`decisions get <key> --json` carries `revisit_when`). Note for the builder: the
  committed index `.hermes/decisions.json` deliberately carries only `path/status/scope/decided_at/
  supersedes`, so the condition must be read from the record, not the index. Nothing must be built
  to detect; only the join and the receipt are missing.
- **false positives**: the lowest of the five, and structural rather than statistical. A hit means
  an author wrote a scope and a clause and the change fell inside both. The residual error mode is a
  scope that is too broad (`scope: *` matches every path in the repo) — a writing error in the
  record, fixable in the record.
- **emits**: one card, and only when a hit exists.
- **done**: the record is either updated — a merged diff touching `docs/decisions/<key>.md`, with
  `hpipe decisions check` green — or explicitly confirmed still true, in which case the completion
  names the record and the reason. A card closed with "looked at it" is not done.
- **cost when wrong**: one record read at planning time. Cheapest of the five.
- **verdict**: **adopt as source 1.** It is the strongest candidate precisely because the repo
  already stores it and nothing consumes it.

### 1. A dependency changed

- **signal**: exists in halves. `hpipe deps scan` (`depsscan.py`) already re-verifies
  `.hermes/deps/<slug>.json` offline and emits `GATE:deps:` findings into
  `.hermes/artifacts/last-deps-scan.json`; intake §1b already forces a record *before* a package is
  added. What is missing is the landed case: the package name is visible in the manifest/lockfile
  diff (`pyproject.toml` + `uv.lock` here, `package.json` + `pnpm-lock.yaml` where frontend), so the
  join is "changed lockfile line names a package that has a record".
- **false positives**: low. A record exists only for a package janne decided on, so a hit means a
  decided dependency moved. Errors come from broad lockfile rewrites that re-pin everything at once,
  which is a real but visible event.
- **emits**: one card, or nothing — never a gate failure. `deps scan` keeps owning verification, and
  D-E7 stands: promotion to a FAIL gate is a follow-up gated on a measured noise rate.
- **done**: the record's advisory headline and popularity state are read and either acted on or
  recorded as unchanged at the new version; `hpipe deps scan` still exits 0.
- **cost when wrong**: an interruption about a real advisory — the cheapest kind of wrong. A version
  bump that was supposed to take a fix must not pass silently; that is already this repo's rule for
  `replaces`.
- **verdict**: **adopt as source 3**, read-only. This is the one source janne can drop without
  touching the mechanism (the "accept without the dependency source" option in *Decision*).

### 2. A shared abstraction changed (many callers route through it)

- **signal**: exists, and needs a snapshot. `hpipe graph query references <symbol-id>` lists callers
  and `hpipe impact <path>` already prints the bounded closure of a change
  (`src/hermes_pipeline/impact.py`), advisory, at review start; `graph query orphans` is the
  consumable-symbol queue and PR #51 / the P5 graph card already own that surface. Nothing needs
  building for detection.
- **false positives**: high as a *card* trigger and that is the whole point — a shared file's closure
  is wide by definition, so "this change reached many files" fires on every ordinary edit to a
  shared module. It is a correct review surface and a useless to-fix list.
- **emits**: nothing new. Keep the existing advisory at review start — which is exactly where the
  question "what else does this touch" belongs — and note that `orphans` already defines its unit as
  adjudication ("explain yourself", never "delete"), not as a task.
- **done**: n/a while it stays review-time advice.
- **cost when wrong**: a card per shared-file edit, which is the card factory this design is meant
  to avoid.
- **verdict**: **defer as a trigger.** Revive when a graph snapshot exists on the machine that runs
  the loop (the orphans queue can then join the same report) and when a measured number supports a
  width threshold. `hpipe impact` also needs a built snapshot, and requiring a graph build at merge
  time is a cost this first version should not pay.

### 3. A pattern recurred N times (the same shape solved ad hoc in three places)

- **signal**: none exists. `hpipe graph query cochange` measures *coupling* — pair weights from the
  repository's own commits — and the README is explicit that nothing there judges which pair belongs
  together. Coupling is not duplication; two files that always change together are usually the
  opposite of a repeated solution. Detecting "the same shape solved three times" is semantic
  matching: judgement, with no ground truth and an unbounded false-positive tail.
- **false positives**: unknown, which is the finding. A detector whose noise rate cannot be stated
  in advance cannot be promoted past advisory, and this one has no measured rate at all.
- **emits / done / cost when wrong**: undefined until a signal exists.
- **verdict**: **defer, explicitly.** Revive when the board can name a real duplication dispute —
  the same fix applied to three files in one PR, or a reviewer naming a pattern by hand — because
  that instance is the ground truth a detector would be measured against. Building the detector
  first is how a loop starts emitting "you have three functions that each call `len()`".

### 4. External signal: bug report, review finding, a test that started flaky

- **signal**: partly exists, partly does not. A bug report is already `pipeline-intake`'s input. A
  review finding is already a comment on the PR and is fixed in the same PR — the review loop
  demonstrably works (PR #41 needed a QA round 1 fix, PR #58 the bold-verdict tolerance; both landed).
  A flaky test is currently **unobservable**: CI here is one `unit` job with no retry records, so
  "started flaky" is not a fact the system can state today.
- **false positives**: for the two existing halves, none that this loop would add, because it would
  add nothing. For a flake detector the rate depends entirely on a retry signal that does not exist.
- **emits**: a bug report emits an intake card *today*, with no loop involved; a review finding
  emits a fix in its own PR.
- **done**: already defined by intake and by the review gates.
- **cost when wrong**: n/a for the existing halves; for flakiness, a re-run of a green test is the
  classic noise that teaches everyone to ignore red.
- **verdict**: **defer.** Nothing here belongs to trigger selection; the only buildable item is a
  flake detector, which is its own card with its own evidence requirement (CI job history), and this
  design does not change if it later feeds the same report.

### 5. A `ponytail:` comment marked a known ceiling that is now close to being hit

- **signal**: exists. The convention is already in use on `main` (6 marker lines, listed in this
  record's evidence), the marker text carries both the ceiling and the upgrade trigger, and the
  `ponytail-debt` skill owns the scan rule. The join that keeps this cheap: scan **only the diff's
  added and removed lines**, so a marker in untouched prose cannot fire.
- **false positives**: low but not zero, and here the repo supplies a measured example. A naive
  repo-wide `grep ponytail:` on `main` already returns `tests/fixtures/verdict_comments.json:10` — a
  review comment body that merely *quotes* a marker. Restricting to diff lines removes the untouched
  case; a future edit *to* that fixture would still hit. Two further limits: the comment-prefix rule
  means a marker written in a docstring (as `impact.py:627` does) is not found at all, and a marker
  with no upgrade path is exactly the one that rots.
- **emits**: one card, subject to the same cap as every other source.
- **done**: the ceiling is either raised (the upgrade path is implemented — a diff on that file) or
  re-affirmed with the trigger rewritten to say why it still holds. A marker deleted without the
  upgrade landing is a silent ceiling, not a done card.
- **cost when wrong**: one comment read. A hit is at most "look at the line this marker sits on".
- **verdict**: **adopt as source 2.** Same shape as source 1 — an authored condition — at slightly
  lower precision, because a marker is scoped by position rather than by a declared scope.

## Rejected because

Each of these is deferred, not dismissed, and each names what would revive it.

- **The impact-closure width as a card trigger** — a wide closure is normal for a shared file, so
  the trigger fires on ordinary work and emits a card per shared edit. It stays where it is
  (advisory at review start). Revive with a graph snapshot on the merge host and a measured width
  threshold.
- **Pattern recurrence** — no detector, no ground truth, and co-change weight is coupling rather
  than duplication. Revive from a named duplication dispute, so the detector has something to be
  measured against.
- **External signal** — bug reports are intake's input and review findings are fixed in their own
  PR; nothing to build. A flake detector needs CI history that does not exist yet; its own card.
- **The `orphans` queue as a source** — the right question ("what did this landing orphan?") and the
  wrong first version: it needs a graph snapshot, which this command deliberately does not. The
  README already defines its unit as adjudication; join it to the same report when a snapshot is
  available.
- **Promoting `hpipe revisit` to a blocking gate** — the repo's own precedent (D-E7 for `deps scan`)
  is advisory first, promotion only on a measured noise rate over real repositories. No measurement
  exists, so no gate. This is the single most important deferral: a gate here would make every
  landing red until the team learns to pass it by habit.
- **A scheduler, a cron job, or a push loop** — a push loop must guess its trigger and cannot see
  the diff; a pull step at merge already has it. YAGNI until a landing happens that nobody looks at.
- **A card per landed PR** — the failure mode the ask itself names. Hence the cap of one, and the
  explicit permission to emit zero.
- **A framework with stages, kinds, or a new card type** — one command and one skill paragraph. If
  this design needs a lifecycle to be implementable, it is wrong.
- **A `ponytail:` marker scanner as a separate tool** — `ponytail-debt` already harvests markers;
  the loop needs five lines of diff scanning, not a second owner of the same convention.

## Design decisions

**The join, precisely.** Input: a diff range, resolved by the same named base chain `hpipe check`
already uses (`--since <ref>` when CI names it, otherwise the resolution order documented in the
README, including its refusal to fall back to `HEAD~1`). Then, per source:

| source | hit when | condition text read from |
|---|---|---|
| decision record | `scope_matches(record.scope, changed_path)` and `revisit_when` non-empty and status is not `superseded` | the record file (the index omits `revisit_when`) |
| `ponytail:` marker | an added or removed diff line carries the `# ponytail:` or `// ponytail:` prefix | the marker line itself |
| dependency record | a changed manifest/lockfile line names a package with `.hermes/deps/<slug>.json` | the record's advisory headline and popularity state, verbatim |

**Three states, never collapsed** — the repo's own discipline (`SCANNED` / `EMPTY` / `ERROR` in
`hpipe check`; `popular` / `below-threshold` / `unverified` in `deps scan`):

| state | meaning | exit |
|---|---|---|
| `hit` | the join found at least one condition the change lands on | 0 |
| `none` | the diff was obtained and matched nothing — a fact, not a failure | 0 |
| `ERROR` | the diff could not be obtained | 2 |

Plus a per-source state: a source that cannot be read at all (no records, no index) reports
`unmeasured`, never `none`. An empty answer must never be presented as a clean one.

**The build spec** — one card, one sitting:

1. `src/hermes_pipeline/revisit.py`: the join above, stdlib plus the existing package only, no
   network, no graph build, no writes to any record.
2. `src/hermes_pipeline/cli.py`: one `revisit` subparser (`--repo`, `--since`, `--json`), following
   `ux-report` and `deps scan` — an advisory report that is not in the ladder.
3. Artifact `.hermes/artifacts/last-revisit.json` (already gitignored), shaped like
   `last-check.json`: state, hits, and a `provenance` block naming the resolved base, the exact diff
   command, and the file/line counts scanned.
4. Hits capped at 5 printed, with a truthful `... and K more` line — never a silent truncation.
5. Tests (`tests/test_revisit.py`): a fixture repo with one accepted record whose scope matches and
   whose `## Revisit when` is non-empty, one marker on an added line, one marker on an untouched
   line and one in a JSON fixture (both must not hit), one dependency record; assert the hits, the
   `none` state, exit 0/0/2, and that `plan_gates` is unchanged.
6. One section in `skills/pipeline-intake/SKILL.md`: run the command after a landing, read the
   report, at most one card, and the per-source definition of done from *Decision*.

**The lazy alternative, stated so it can be chosen.** If janne wants no new code at all, the step
reduces to `hpipe decisions list --scope <changed path>`, `hpipe decisions get <key>` for each hit,
and a grep of the diff for markers — all of which exist. The cost is the one this repo already
refuses elsewhere: no receipt, so the step is unverifiable and an agent that skips it manufactures
evidence. That is the reason for the command, not enthusiasm for commands.

## Behaviour worth knowing

- **Zero is the normal result.** Most landings re-open nothing. A report that fires on every PR has
  been mis-built, and the cap of one card is what keeps that visible.
- **Sources never merge into one row.** A decision, a marker and a dependency are three different
  IOUs; the report keeps them apart so a reader can drop one without reading the others.
- **The command never edits anything.** It reads records and writes one artifact. Retiring a record
  is a decision (`hpipe decisions set` with `supersedes`), never a side effect of a report.
- **The diff, not the working tree.** A dirty checkout must not produce a hit that no landing
  contains.
- **The marker scan is line-anchored.** Only the lines the diff touches count; the comment prefix
  keeps prose about the convention out, and a docstring mention is missed rather than guessed at.

## Known limitations

- **It only finds conditions somebody wrote down.** Today there is one record (this one) and six
  markers, so the first runs will report `unmeasured` or `none`. That is honest and it is also the
  loop's real risk: a store nobody writes to is inert. The remedy is a writing rule (every accepted
  trade-off gets a `## Revisit when` clause), and the measurement below is what tells us whether the
  rule holds — not a better detector.
- **A scope of `*` matches everything.** Breadth is the author's choice, not the tool's; the report
  prints the scope so a reader can see it.
- **Markers in docstrings, or with no upgrade path, are invisible.** `ponytail-debt` owns that gap.
- **No coupling, duplication, orphan, flake or staleness signal.** Those are the deferred classes,
  each for the reason given in *Rejected because*.
- **The measurement is unproven.** No hit rate exists yet; the numbers in *Revisit when* are a
  prediction, and the record should be superseded if the first window contradicts them.
- **The record format and `docs/doc-stale.py` (PR #41) disagree about `docs/decisions/`.** A record
  declares no `covers:`, so a doc-stale run over `docs/` reads it as `NOFILES` and exits 1. Resolve
  by exempting `docs/decisions/**` in doc-stale, in the card that lands that script. Do not add a
  fingerprint to a decision record.

## Changing it

Invariants a contributor must keep true:

- advisory only: not in `plan_gates`, not in `ci.required_checks`, exit 0 on `hit` and `none`;
- no network, no graph snapshot, no dependency beyond the existing package;
- the three states and the per-source `unmeasured` are never collapsed;
- a report never edits a record, and never emits more than one card per landing;
- the marker scan stays diff-line-anchored, and keeps `ponytail-debt` as the owning scanner.

## Revisit when

This record is re-opened when the loop's own measurement says it is noise or inert. Measured on
`.hermes/artifacts/last-revisit.json` per run and on the board's cards per window:

- **window**: the first 20 landed PRs after the command ships, or 30 days, whichever is later.
  (At the observed rate — 38 merged PRs, 25 of them in four days — 20 PRs is roughly a working week,
  so the day floor is what makes the window meaningful.)
- **the numbers that move**: hits per landed PR, and the share of hits whose card closed with a
  merged diff (not with a confirmation that the condition still held).
- **the loop works** if hits ≤ 5 in 20 PRs (≤ 25%), at least one hit produced a merged change, and
  at least one condition existed to be found at all.
- **the loop is a failure** — supersede this record, delete the command from the merge step — if
  either: hits exceed 25% of landed PRs while fewer than a quarter of them produce a merged change
  (it is noise, and it is teaching everyone to ignore the report); or the window closes with zero
  hits and zero conditions found (it is inert, and the fault is upstream: conditions are not being
  written, so no detector will help).
- **revisit this record earlier** if the impact closure or the `orphans` queue gains a snapshot on
  the merge host — the case for source 4 changes then, and the state of the graph is what would
  change it.

## Verification

Gathered before writing this record (all read-only, on `main`):

```
git grep -n "ponytail:" origin/main            # 6 code markers + 1 quoting fixture
git ls-tree -r origin/main --name-only | grep -c docs/decisions   # 0 -- the store is empty
git show origin/main:src/hermes_pipeline/decisions.py            # :28,:65,:229 revisit_when; :306 scope_matches
gh pr list --state merged --limit 100 --json number --jq length  # 38
```

Not yet verified, because nothing is built: the command's own output, its exit codes, and the hit
rate. Those belong to the card that implements this design, and to the window in *Revisit when*.

## Scope split with t_e6ed72f9

This record owns **trigger selection** — what change is worth re-examining, and what each trigger
costs when it is wrong. The sibling spike `t_e6ed72f9` owns the **unit of iteration** — whether
"done" is per-card or per-feature, what carries state between the cards of one feature, and the
stub-versus-usable-slice question. The two share exactly one interface, and it is the one this
record already fixes: the emitted unit is one card, and its done is defined per source above. Nothing
here defines a second mechanism for iteration, and nothing there should define a second trigger.
