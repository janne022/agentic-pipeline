---
key: improvement-loop
status: proposed
decided_by: janne
decided_at: 2026-09-29
scope: skills/pipeline-intake
supersedes: none
evidence:
  - "38 merged PRs on janne022/agentic-pipeline as of 2026-09-29, 25 of them in the five days before, i.e. all but the 13 merged on 2026-09-29 (gh pr list --state merged --limit 200)"
  - "docs/decisions/ was empty before this record, so no revisit condition was stored anywhere in the tree"
  - "src/agentic_pipeline/decisions.py:229 already parses '## Revisit when' into revisit_when and :306 already answers scope_matches(scope, path) -- and that join already has a consumer: violations_for (:515) is the body of the blocking decision-citation gate, handed the diff's changed paths by runner.py:215-216 and listed in manifest.py:277. What has NO consumer is the condition text: revisit_when is read by the parser (:65, :229), by `decisions set` / `decisions get` (cli.py:97, :261) and by tests, and by nothing that acts on it"
  - "git grep 'ponytail:' on main returns 7 lines; the convention's own scan rule `(#|//) ?ponytail:` -- owned by the ponytail-debt skill, a Hermes plugin skill at ~/.hermes/plugins/ponytail/skills/ponytail-debt, not a file in this tree -- matches 4 of them (src/agentic_pipeline/secrets.py:68, .apipe/pipeline/secrets.py:68, plugins/pipeline-guard/__init__.py:463 and :485). The 3 it misses are an indented comment (src/agentic_pipeline/mergereview.py:150), a docstring line (src/agentic_pipeline/impact.py:627), and tests/fixtures/verdict_comments.json:10, a review comment that merely quotes a marker"
  - "scope breadth is the hit rate, measured over those 38 landings: 22 (58%) touch src/agentic_pipeline; 25 (66%) touch skills/ or .apipe/ (14 skills/ alone, 14 .apipe/ alone, 25 the union); 3 (8%) skills/pipeline-intake; 0 docs/"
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
   non-empty (the store exists and the path×scope join is already gated — `decision-citation`; what
   nothing consumes is the condition text);
2. a `ponytail:` marker whose own line the diff touches — the ceiling is being reached on the line
   that named it;
3. a dependency record under `.apipe/deps/` for a package that the diff's manifest or lockfile
   change names.

`apipe revisit --repo . --since <ref>` performs that join offline — no network, no graph snapshot —
prints the hits, and writes `.apipe/artifacts/last-revisit.json`. It joins only records whose status
is `accepted`: a condition attached to a decision nobody made is not an IOU, and every other surface
in the repo (`violations_for`, `Decision.governs`) gates the same way. It is advisory by
construction: exit 0 for `hit` and for `none`, exit 2 only when the diff cannot be obtained, never in
`plan_gates`, never named by `ci.required_checks`.

The planner runs it after a landing and turns **at most one** hit into a card. Zero hits means zero
cards and that is the expected outcome, not a miss. A hit whose answer is "the condition is still
satisfied" completes its card with the reason recorded — a countable outcome, and one the
measurement below counts separately from a hit that produced a change.

Deferred, each with the condition that would revive it: the impact-closure width as a card trigger,
pattern recurrence, external signal (bug report / review finding / flaky test), the `orphans` queue
as a source, and any promotion of this command to a blocking gate. See *Rejected because*.

**What janne must decide** — this record stays `proposed` until he says which:

- **accept**, and the next card builds `apipe revisit` (one module, one CLI row, one test file);
- **accept without the dependency source** (sources 1 and 2 only: the two authored condition stores);
- **reject**, and the pipeline stays additive — the board keeps accumulating features and never
  re-opens one.

Nothing is built before this record is `accepted`. House rule: a decision the user did not make is
`proposed`.

## Why

The pipeline is intake → spec → build → review → merge, and nothing in it revisits a shipped thing.
Measured on 2026-09-29: 38 merged PRs, 25 of them in the preceding five days (all but the 13 merged
that day), the earliest on 2026-09-24. No card in that history asks what an earlier landing made
obsolete, and the board's own record of a landing is a status flip (`tasks.result` is empty), so a
landed change leaves no question behind it. A loop that only adds is how a system accumulates
features and never improves.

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

Three sources, all already written by this repo:

- `src/agentic_pipeline/decisions.py` stores `scope:` in frontmatter and parses the `## Revisit when`
  section into `revisit_when` (`:28`, `:65`, `:229`), and `scope_matches()` (`:306`) already answers
  "does this path fall under this record". **That join has a consumer and a gate already**:
  `violations_for` (`:515`) is the body of the blocking `decision-citation` gate, handed the diff's
  changed paths by `runner.py:215-216` and listed in `manifest.py:277` — a changed file under an
  accepted record's scope must cite the record in the PR body's `## Decisions` block. What nothing
  consumes is the *condition text*: `revisit_when` is read by the parser, by `decisions set` /
  `decisions get` (`cli.py:97`, `:261`) and by tests, and by nothing that acts on it.
- the `ponytail:` marker convention writes a ceiling and its upgrade path into one comment block, and
  the `ponytail-debt` skill (a Hermes plugin skill at
  `~/.hermes/plugins/ponytail/skills/ponytail-debt`, not a file in this tree) already owns the scan
  rule (`(#|//) ?ponytail:`), including the rule that the comment prefix is what keeps prose *about*
  the convention out of the ledger.
- `src/agentic_pipeline/depsscan.py` plus `.apipe/deps/<slug>.json` already hold a decided package's
  popularity state and advisory headline, verified offline by `apipe deps scan`.

So the missing piece is not a detector, and not even the join. It is one consumer **of the condition
text**, plus the receipt that makes running it verifiable.

## The five candidate classes, evaluated

The ask named five. Each is evaluated below on the five facts it asked for: the mechanical signal,
the expected false-positive rate and why, the unit of work it emits, what "done" means for that
unit, and the cost when it is wrong.

### 0. The class the list misses: `## Revisit when` on a decision record

- **signal**: exists. `load_decisions()` walks `**/docs/decisions/*.md` (`record_paths`,
  `decisions.py:234-242`), so a record can live beside the thing it governs; `scope_matches(scope,
  path)` (`decisions.py:306`) tests a changed path against a record's `scope:`; the condition text
  is on the record (`decisions get <key> --json` carries `revisit_when`). The join is the *same* join
  the `decision-citation` gate already performs (`violations_for`, `:515`, wired at `manifest.py:277`
  and fed by `runner.py:215-216`), which is the precedent to follow, not a helper to invent. Note for
  the builder: the committed index `.apipe/decisions.json` deliberately carries only
  `path/status/scope/decided_at/supersedes`, so the condition must be read from the record, not the
  index. Nothing must be built to detect; the missing piece is a consumer of the condition text and
  the receipt.
- **false positives**: the lowest of the five, and structural rather than statistical. A hit means an
  author wrote a scope and a clause and the change fell inside both. The residual error mode is a
  scope that is too broad — and the scope *is* the hit rate, measured: of the last 38 landings, 22
  (58%) touch `src/agentic_pipeline`, 25 (66%) `skills/` or `.apipe/` (14 each, union 25), 3 (8%)
  `skills/pipeline-intake`, 0 `docs/`. A directory prefix is the format's unit (`_scope_dir`,
  `decisions.py:345`), so a record cannot be scoped to a single file; the author's choice is which
  directory, and the rule is the tightest one whose change bears on the condition.
- **emits**: one card, and only when a hit exists.
- **done**: the record is either superseded — a merged new record carrying `supersedes: <key>`, with
  `apipe decisions check` green; D1.3 rule 2 forbids rewriting the old file — or explicitly confirmed
  still true, in which case the completion names the record and the reason. A card closed with
  "looked at it" is not done.
- **cost when wrong**: one record read at planning time, plus one card that closes as a
  confirmation. Cheapest of the five.
- **verdict**: **adopt as source 1.** The store exists, the path×scope join already has a consumer
  (the citation gate) so the shape of a hit is already understood here, and what nothing consumes is
  the condition text.

Two consequences of that precedent are worth writing down. (a) `scope:` is not a private field for
this loop: it is what the decision *governs*, and the loop reuses exactly that meaning instead of
defining a second one. (b) A record's scope already has consequences independent of the loop — the
citation gate fails a PR that changes a governed path without citing the record — so a badly scoped
record was already a problem, and the report printing the scope on every hit shows the same number
the gate already acts on.

### 1. A dependency changed

- **signal**: exists in halves. `apipe deps scan` (`depsscan.py`) already re-verifies
  `.apipe/deps/<slug>.json` offline and emits `GATE:deps:` findings into
  `.apipe/artifacts/last-deps-scan.json`; intake §1b already forces a record *before* a package is
  added. What is missing is the landed case: the package name is visible in the manifest/lockfile
  diff (`pyproject.toml` + `uv.lock` here, `package.json` + `pnpm-lock.yaml` where frontend), so the
  join is "changed lockfile line names a package that has a record".
- **false positives**: low. A record exists only for a package janne decided on, so a hit means a
  decided dependency moved. Errors come from broad lockfile rewrites that re-pin everything at once,
  which is a real but visible event.
- **emits**: one card, or nothing — never a gate failure. `deps scan` keeps owning verification, and
  D-E7 stands: promotion to a FAIL gate is a follow-up gated on a measured noise rate.
- **done**: the record's advisory headline and popularity state are read and either acted on or
  recorded as unchanged at the new version; `apipe deps scan` still exits 0.
- **cost when wrong**: an interruption about a real advisory — the cheapest kind of wrong. A version
  bump that was supposed to take a fix must not pass silently; that is already this repo's rule for
  `replaces`.
- **verdict**: **adopt as source 3**, read-only. This is the one source janne can drop without
  touching the mechanism (the "accept without the dependency source" option in *Decision*).

### 2. A shared abstraction changed (many callers route through it)

- **signal**: exists, and needs a snapshot. `apipe graph query references <symbol-id>` lists callers
  and `apipe impact <path>` already prints the bounded closure of a change
  (`src/agentic_pipeline/impact.py`), advisory, at review start; `graph query orphans` is the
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
  width threshold. `apipe impact` also needs a built snapshot, and requiring a graph build at merge
  time is a cost this first version should not pay.

### 3. A pattern recurred N times (the same shape solved ad hoc in three places)

- **signal**: none exists. `apipe graph query cochange` measures *coupling* — pair weights from the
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
  demonstrably works (PR #41 needed a QA round 1 fix, PR #58 the bold-verdict tolerance).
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

- **signal**: exists. The convention is already in use on `main` (the owning scan rule finds 4 marker
  lines, listed in this record's evidence; a naive `ponytail:` grep finds 7, three of which the
  convention's own rule would not call markers), the marker and the comment lines under it carry the
  ceiling and the upgrade trigger, and `ponytail-debt` owns the scan rule. The join that keeps this
  cheap: scan **only the diff's added and removed lines**, so a marker in untouched prose cannot
  fire.
- **false positives**: low but not zero, and here the repo supplies a measured example. On `main` a
  naive repo-wide `grep ponytail:` returns 7 lines where the owning rule `(#|//) ?ponytail:` returns
  4: the extras are an indented comment (`mergereview.py:150`), a docstring line (`impact.py:627`)
  and `tests/fixtures/verdict_comments.json:10`, a review comment that merely *quotes* a marker.
  Restricting to diff lines removes the untouched cases; a future edit *to* that fixture would still
  hit, so the scan borrows the owner's rule and inherits its two misses rather than defining a
  looser second one. Two further limits: the ceiling is on the marker line but the upgrade path is on
  the comment lines *under* it, so an upgrade implemented without touching the marker line is missed
  (the scan is line-anchored on the marker), and a marker with no upgrade path is exactly the one
  that rots.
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
- **Promoting `apipe revisit` to a blocking gate** — the repo's own precedent (D-E7 for `deps scan`)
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

**The join, precisely.** Input: a diff range, resolved by the same named base chain `apipe check`
already uses (`--since <ref>` when CI names it, otherwise the resolution order documented in the
README, including its refusal to fall back to `HEAD~1`). Then, per source:

| source | hit when | condition text read from |
|---|---|---|
| decision record | status is `accepted`, `scope_matches(record.scope, changed_path)`, and `revisit_when` is non-empty | the record file (the index omits `revisit_when`; read it through the index's `path`) |
| `ponytail:` marker | an added or removed diff line matches the owning rule `(#\|//) ?ponytail:` | the marker line and the comment lines under it |
| dependency record | a changed manifest/lockfile line names a package with `.apipe/deps/<slug>.json` | the record's advisory headline and popularity state, verbatim |

Two conditions the table cannot hold in a cell. A `proposed`, `rejected` or `superseded` record never
fires — a condition attached to a decision nobody made is not an IOU, and `Decision.governs`
(`to_json`) and `violations_for` gate the same way. And a record's own file never counts as a changed
path for its own hit: D1.1 puts a record under its own scope (`_scope_dir`, `decisions.py:345`), so
counting it would make every edit or supersession of the record re-open the record, forever.

That is also why this record sits at `skills/pipeline-intake/docs/decisions/improvement-loop.md`:
its scope is `skills/pipeline-intake`, and only a repo-wide record sits at the repo root.

**Three states, never collapsed** — the repo's own discipline (`SCANNED` / `EMPTY` / `ERROR` in
`apipe check`; `popular` / `below-threshold` / `unverified` in `deps scan`):

| state | meaning | exit |
|---|---|---|
| `hit` | the join found at least one condition the change lands on | 0 |
| `none` | the diff was obtained and matched nothing — a fact, not a failure | 0 |
| `ERROR` | the diff could not be obtained | 2 |

Plus a per-source state: a source that cannot be read at all (no records, no index) reports
`unmeasured`, never `none`. An empty answer must never be presented as a clean one.

**The build spec** — one card, one sitting:

1. `src/agentic_pipeline/revisit.py`: the join above, stdlib plus the existing package only, no
   network, no graph build, no writes to any record.
2. `src/agentic_pipeline/cli.py`: one `revisit` subparser (`--repo`, `--since`, `--json`), following
   `ux-report` and `deps scan` — an advisory report that is not in the ladder.
3. Artifact `.apipe/artifacts/last-revisit.json` (already gitignored), shaped like
   `last-check.json`: state, hits, and a `provenance` block naming the resolved base, the exact diff
   command, and the file/line counts scanned.
4. Hits capped at 5 printed, with a truthful `... and K more` line — never a silent truncation.
5. Tests (`tests/test_revisit.py`): a fixture repo with one accepted record whose scope matches and
   whose `## Revisit when` is non-empty, one accepted record whose scope does not match, one
   `proposed` record whose scope does match (must not hit), one marker on an added line, one marker
   on an untouched line and one in a JSON fixture (both must not hit), one dependency record; assert
   the hits, the `none` state, exit 0/0/2, and that `plan_gates` is unchanged.
6. One section in `skills/pipeline-intake/SKILL.md`: run the command after a landing, read the
   report, at most one card, and the per-source definition of done from *Decision*.

**The lazy alternative, stated so it can be chosen.** If janne wants no new code at all, the step
reduces to `apipe decisions list --scope <changed path> --status accepted`, `apipe decisions get
<key>` for each hit, and a grep of the diff for markers using the owner's rule — all of which exist.
The cost is the one this repo already refuses elsewhere: no receipt, so the step is unverifiable and
an agent that skips it manufactures evidence. That is the reason for the command, not enthusiasm for
commands.

## Behaviour worth knowing

- **Zero is the normal result.** Most landings re-open nothing. A report that fires on every PR has
  been mis-built, and the cap of one card is what keeps that visible.
- **Sources never merge into one row.** A decision, a marker and a dependency are three different
  IOUs; the report keeps them apart so a reader can drop one without reading the others.
- **The command never edits anything.** It reads records and writes one artifact. Retiring a record
  is a decision (`apipe decisions set` with `supersedes`), never a side effect of a report.
- **The diff, not the working tree.** A dirty checkout must not produce a hit that no landing
  contains.
- **The marker scan is line-anchored.** Only the lines the diff touches count; the comment prefix
  keeps prose about the convention out, and a docstring mention is missed rather than guessed at.

## Known limitations

- **It only finds conditions somebody wrote down.** Today there is one record (this one) and four
  markers the owning rule can see, so the first runs will report `unmeasured` or `none`. That is
  honest and it is also the loop's real risk: a store nobody writes to is inert. The remedy is a
  writing rule (every accepted trade-off gets a `## Revisit when` clause), and the measurement below
  is what tells us whether the rule holds — not a better detector.
- **A record's scope is its hit rate.** `scope_matches` treats `*` as every path
  (`decisions.py:306-310`), so a record that governs everything fires on every landing, and hits
  that only ever close as "still true" are the failure *Revisit when* below names. Measured over the
  last 38 landings: 22 (58%) touch `src/agentic_pipeline`, 25 (66%) `skills/` or `.apipe/` (14 each,
  union 25), 3 (8%)
  `skills/pipeline-intake`, 0 `docs/`. This record is scoped to `skills/pipeline-intake` — the
  loop's step, the tightest directory whose change bears on its condition — and deliberately not to
  the package the command will live in, because a `src/agentic_pipeline` scope would fire on most
  landings and say nothing. A directory prefix is the format's unit, so "the command's own file" is
  not expressible as a scope; the report prints the scope on every hit so an over-broad one is
  visible, and the remedy for one is a superseding record.
- **Markers in docstrings, indented markers, or markers with no upgrade path are invisible.** The
  owning rule `(#|//) ?ponytail:` misses two of the seven `ponytail:` lines on `main` today
  (`src/agentic_pipeline/mergereview.py:150`, `src/agentic_pipeline/impact.py:627`); `ponytail-debt` —
  a Hermes plugin skill at `~/.hermes/plugins/ponytail/skills/ponytail-debt`, not a file in this
  tree — owns that gap, and the join borrows its rule rather than defining a second scanner.
- **The marker scan is line-anchored on the marker line, and the upgrade path is not on it.** All
  four markers the owning rule matches put the ceiling on the marker line and the upgrade path on
  the comment lines under it, so an upgrade implemented without rewriting the marker line does not
  hit. Deliberate: the alternative widens the window until every comment near a marker counts.
  Revive by extending the window to the contiguous comment block under the marker when a real
  upgrade shows up as a miss.
- **Source 3 cannot fire yet.** `.apipe/deps/` holds no record on `main` today
  (`git ls-tree -r origin/main | grep -c '^\.apipe/deps/'` → 0), so the dependency source
  contributes nothing until the first `.apipe/deps/<slug>.json` lands. Inert by absence of input,
  not by a broken rule — the same failure the whole loop has, one store over.
- **No coupling, duplication, orphan, flake or staleness signal.** Those are the deferred classes,
  each for the reason given in *Rejected because*.
- **The measurement is unproven.** No hit rate exists yet; the numbers in *Revisit when* are a
  prediction, and the record should be superseded if the first window contradicts them.
- **The record format and doc staleness disagree about records.** `scripts/doc-stale.py` (PR #41,
  **open** — not on `main`, where the script does not exist) walks its path arguments for `*.md` and
  reads a file with no `covers:` as `NOFILES`, which is `bad += 1` and exit 1; a decision record
  declares no `covers:`. Verified on that PR's head: a run whose paths include a record — the
  default (`docs`) does not, a run over `skills/` (which holds this record) does — fails. Resolve by
  exempting decision records in doc-stale (its `FM_KEYS` already lists `scope` / `decided_by` /
  `decided_at`, so a `decided_by` in the frontmatter identifies one) or the `**/docs/decisions/**`
  convention, in the card that lands that script. Do not add a fingerprint to a decision record.

## Changing it

Invariants a contributor must keep true:

- advisory only: not in `plan_gates`, not in `ci.required_checks`, exit 0 on `hit` and `none`;
- a decision-record hit gates on `accepted`; `proposed`, `rejected` and `superseded` never fire;
- no network, no graph snapshot, no dependency beyond the existing package;
- the three states and the per-source `unmeasured` are never collapsed;
- a report never edits a record, and never emits more than one card per landing;
- the marker scan stays diff-line-anchored and borrows `ponytail-debt`'s rule instead of defining a
  second scanner for the same convention (`ponytail-debt` lives at
  `~/.hermes/plugins/ponytail/skills/ponytail-debt`, outside this tree).

## Revisit when

This record is re-opened when the loop's own measurement says it is noise or inert. Measured on
`.apipe/artifacts/last-revisit.json` per run and on the board's cards per window:

- **window**: the first 20 landed PRs after the command ships, or 30 days, whichever is later.
  (At the observed rate — 38 merged PRs, 25 of them in the five days before — 20 PRs is roughly a
  working week, so the day floor is what makes the window meaningful.)
- **the numbers that move**: hits per landed PR, and the share of hits whose card closed with a
  merged diff (not with a confirmation that the condition still held).
- **the loop works** if hits ≤ 5 in 20 PRs (≤ 25%), at least one hit produced a merged change, and
  at least one condition existed to be found at all.
- **the loop is a failure** — supersede this record, delete the command from the merge step — if
  either: hits exceed 25% of landed PRs while fewer than a quarter of them produce a merged change
  (it is noise, and it is teaching everyone to ignore the report; a *single* record whose scope is
  wide enough to hit on most landings reads the same way, and the fix there is the scope, not the
  loop); or the window closes with zero hits and zero conditions found (it is inert, and the fault
  is upstream: conditions are not being written, so no detector will help).
- **revisit this record earlier** if the impact closure or the `orphans` queue gains a snapshot on
  the merge host — the case for source 4 changes then, and the state of the graph is what would
  change it.

## Verification

Gathered before writing this record (all read-only, against `origin/main` and GitHub):

```
git grep -n "ponytail:" origin/main                         # 7 lines
git grep -nE '(#|//) ?ponytail:' origin/main                # 4 of them, the owning rule
git ls-tree -r origin/main --name-only | grep -c docs/decisions   # 0 -- the store is empty
git show origin/main:src/agentic_pipeline/decisions.py       # :65,:229 revisit_when; :306 scope_matches; :515 violations_for
git grep -n "scope_matches" origin/main -- src tests        # :338 filter_records, :515 violations_for, one test
git show origin/main:src/agentic_pipeline/runner.py | sed -n '211,216p'   # the diffs x scope join, in the ladder
gh pr list --state merged --limit 200 --json number --jq length          # 38
gh pr list --state merged --limit 200 --json files --jq '[.[]|select(.files|any(.path|startswith("src/agentic_pipeline")))]|length'   # 22 of 38  # g0:allow:secrets docs/decisions/agentic-pipeline-rename.md: package path, not a secret
git show pr41:scripts/doc-stale.py                          # NOFILES -> exit 1, on that PR's head only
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
