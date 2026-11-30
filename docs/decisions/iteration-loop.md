---
key: iteration-loop
status: proposed
decided_by: janne
decided_at: 2026-09-29
scope: "*"
supersedes: none
evidence:
  - "board at 2026-09-29: 217 cards (152 done, 16 ready, 29 todo, 4 review, 3 blocked, 2 running, 11 archived); 38 merged PRs, 38,337 additions / 353 deletions, all landed 2026-09-24..2026-09-29 (sqlite3 ~/.hermes/kanban/boards/pipeline/kanban.db; gh pr list --state merged --limit 200 --json additions,deletions,changedFiles,files)"
  - "22 open PRs carrying 27,249 additions / 175 deletions; 18 green, 4 red, 8 CONFLICTING; 10 of the 22 are green AND mergeable (gh pr list --state open --json additions,deletions,mergeable,statusCheckRollup,createdAt)"
  - "10 of those 22 open PRs belong to a card whose status is already done; 8 of the 10 declare the PR URL itself as completion_contract (join tasks.completion_contract x tasks.status x pr headRefName)"
  - "the exact-PR-URL contract does not require the PR to be merged: the PR query reads state, the guard is `pr['state'] not in {'OPEN','MERGED'}` and the only terminal refusal is closed-and-unmerged, so a green OPEN head certifies a card (hermes_cli/kanban_pr_acceptance.py:76,142,185 on the live install)"
  - "last 20 merged PRs (2026-09-26..2026-09-29): 18,184 additions / 163 deletions; 20/20 add or edit a test file; 8 touch src/agentic_pipeline/cli.py; 7 are repairs (title begins fix/test) of surfaces merged one to four days earlier"
  - "module rework clusters, source files touched by more than one merged PR: src/agentic_pipeline/mergereview.py 4 (#34,#53,#54,#58), mergedecide.py 3 (#34,#53,#54), diffsource.py 3 (#20,#23,#25), repo_graph/{store,service}.py 3 each (#9,#62,#63)"
  - "the three merge-gate repair cards t_79a27aa7, t_7bbedf51, t_23fd4143 all have parents=[] -- no edge to the card that shipped the gate they repair (task_links)"
  - "the one fan-out of one feature across sibling cards, t_9e20fcd3 into 5 children, assembled into PR #12 and its QA audit t_2d4ce313 returned FAIL: 13 of 14 criteria pass, 1 blocking. docs/catalog-spec.md at 4d38a32faf computes the derived entry `state` two contradictory ways -- the state block after the table of 'which bucket a fact lands in' says precedence stale > unverified > verified, while 5.4 makes `verified` also require updated_at <= reviewed_at and makes unknown/unattributed outrank stale. PR #12 is still OPEN"
  - "tasks.result is empty on 140 of 152 done cards (12 carry a line); read through the latest run of each done card, task_runs.metadata parses as JSON on all 152, while changed_files is present-and-non-empty on only 30, empty on 6 and absent on 116 (the three sum to 152); project_id is NULL on 217 of 217 cards (re-measured 2026-09-30 03:46Z over 199 done cards, same reading: 40 / 10 / 149, JSON on all 199)"
  - "8 done cards completed having shipped nothing, on a premise that was already satisfied on main: t_82c45945, t_cf8cfb4d, t_33e60176, t_223cd040, t_b66ccaeb, t_c4e23128, plus 2 older (run summaries + metadata.changed_files)"
  - "ponytail is enabled full on the 5 existing profiles (backend-worker, frontend-worker, planner, qa-judge, researcher; config.yaml plugins list), and backend-worker/SOUL.md:7 already carries 'ships the smallest change that satisfies the acceptance criteria'"
  - "scope split: kanban t_096f55ec owns trigger selection (which condition re-opens work); this record, t_e6ed72f9, owns the unit of iteration and the stub question"
---

# The iteration loop: a boundary is only as good as the observable at it

## Decision

**One rule, applied in three places. No new mechanism: every part of this already exists in the
tree.**

The rule: **a piece of work is a card only if the piece is observable on its own, and the
observable is what the card's acceptance criterion names.** Where two cards must agree, the
agreement is itself one of the observables.

Three applications, each reusing something this repository already owns:

1. **A card boundary is legitimate only where the piece it delivers is usable on its own.** This
   is `skills/pipeline-worker/SKILL.md`'s *When not to stack* rule ("stay one PR unless the change
   spans ≥3 distinct concerns and at least one concern is usable on its own — a reviewer could
   approve that layer without the others present"), applied to intake instead of to `gh stack`. A
   piece that is not usable on its own is a layer of one card, not a card.
2. **The criterion names an observable the person who asked can perform** — a command that exits
   0, or a file whose content they read. "Draft §4 of the spec" is not an observable.
   "`apipe catalog match npm:left-pad` prints `state` and its two accounting lists" is.
3. **A repair card carries a `parents` edge to the card that shipped the defect, and a fan-out
   card states what it consumes from its parents and what it owns.** The edge already exists in
   `task_links` and is simply not being used for repairs; the consume/own line is one line of card
   body and is exactly where the seam defect of §3.6-versus-§5.4 would have been caught.

Plus one obligation that is already the planner's and is currently unmet, needing no rule at all
because the measurement states it: **a PR that is green and mergeable is the planner's next
action, before any new card is created.** Ten such PRs are open as this is written.

**What janne must decide.** This record stays `proposed` until he says which:

- **accept all three applications** — the next card writes them into `pipeline-intake` and the
  `pipeline-worker` Stack section, and changes nothing else;
- **accept 1 and 2**, and leave the repair edge to habit;
- **reject** — the board keeps its present definition of done: green at the exact head, per card,
  landed or not.

Nothing is built before this record is `accepted`. House rule: a decision the user did not make is
`proposed`.

## The measurement, before the design

### The window and the ratio

217 cards: 152 done, 16 ready, 29 todo, 4 review, 3 blocked, 2 running, 11 archived. 38 merged
PRs, **38,337 additions against 353 deletions** (109:1) across six days. The last 20 merged PRs
(2026-09-26 to 09-29) are **18,184 additions against 163 deletions**, median 554 lines, **20 of 20
carrying a test file**.

**At the level of landed PRs the fear is not confirmed.** Reading the last 20 by their diffstat,
titles and file sets: 8 add or extend a CLI verb (`src/agentic_pipeline/cli.py`), and the rest add a
gate, a skill, or a data contract. **Zero are stubs-that-need-a-sibling.** Nothing landed here
returns a placeholder, and nothing landed here was unusable by itself. If the question were "does
the ladder ship half-built commands", the answer would be no, and janne's suspicion would be
wrong.

**The failure mode is real and it is somewhere else.** Three findings, all measured, none of them
about diff size.

### F-1: done does not mean landed

**22 open PRs carry 27,249 additions against 175 deletions — about 40% of everything this board has
ever produced, unlanded.** Eight of the 22 are CONFLICTING; four are RED. **Ten of the 22 belong to
a card whose status is already `done`,** and eight of those ten declare the PR URL itself as
`completion_contract`.

That is janne's sentence almost verbatim — "a board of half-features that each satisfy a contract
and none of which is a thing a person uses" — and it is not caused by shipping something small. It
is caused by the strongest certification the board has meaning "CI is green at this head". Read at
the code level, the gate is explicit about it: the PR query reads `state`, the guard refuses only
when the state is outside `{OPEN, MERGED}`, and the one terminal refusal is *closed and not
merged*. **An OPEN, green PR certifies a card.** So a card can be done, reviewed, gated, and
never reach a person; and nothing in the board's own record distinguishes that from a card whose
work is live.

### F-2: iteration already happens, unowned and unlinked

**7 of the last 20 merged PRs are repairs** of surfaces merged one to four days earlier, and the
repair clusters are dense: `mergereview.py` carries 4 PRs (#34, #53, #54, #58), `mergedecide.py` 3,
`diffsource.py` 3, `repo_graph/{store,service}.py` 3 each. Two of those repairs are repairs of a
*green, contract-satisfying* gate that was still wrong — #54 (a REQUEST CHANGES verdict satisfied a
sign-blind review gate) and #58 (a bold-wrapped `**Reviewer:**` marker was silently not counted).

So the iteration loop janne does not know how to handle **already exists on this board**. It is
reactive (found by accident), it is emitted as a fresh card, and **the three merge-gate repair
cards carry `parents=[]`** — no edge to the card that shipped the gate. Nobody owns a module and
nobody can ask whether it is finished, because nothing on the board says these four PRs are one
thing. This is the case for making repairs explicit, and it is the case *against* inventing a
feature entity to do it: the edge is already in the schema and is simply not used.

### F-3: the one real fan-out passed every card and contradicted itself at the seam

The only time this board decomposed one feature into sibling cards, it split the catalog spec into
five children of `t_9e20fcd3`. Every child satisfied its own contract. The assembled document did
not: at `4d38a32faf`, §3.6 computes the derived entry `state` with precedence
`stale > unverified > verified`, while §5.4 makes `verified` additionally require
`updated_at <= reviewed_at` and makes unknown/unattributed facts outrank stale. The QA audit
(`t_2d4ce313`) returned FAIL — 13 of 14 criteria pass, one blocking — reproduced by execution on
the document's own §3.11 example. **PR #12 is still open.**

This is the stub problem in its real form. Not a stub that needs a sibling: **a set of parts that
each pass and do not fit.** And it is exactly what the repository's existing rule forbids — a layer
whose top restates a definition its bottom owns is not a read order, and the split was into *parts*
(entry contract, query surface, provenance) rather than into *seams*. Note what caught it: not the
card gates, not CI, but a separately-created QA card whose criterion was "does the whole hang
together". That is a check that exists in this pipeline, and it worked.

### The ask's premise needs one correction

`tasks.result` is empty on **140 of 152** done cards, not on every one — 12 carry a line. The board
does hold what shipped, one table over, but read through the **latest run of each done card**:
`task_runs.metadata` parses as JSON on **all 152**, while the `changed_files` key inside it is
present-and-non-empty on only **30**, empty on **6**, and absent on **116** — the three figures sum
to 152, and no done card lacks parseable metadata. (Re-measured 2026-09-30 03:46Z over 199 done
cards, the same reading gives 40 / 10 / 149 and JSON on all 199.) And `project_id`, the grouping
column the schema already provides, is NULL on **217 of 217** cards. The gap is therefore not a
missing column. It is that the structured handoff is optional in practice: `metadata` reaches every
completion, but only 30 of the 152 name what shipped, and `tasks.result` is filled by almost no
path. The fix is in *The board's record of what shipped* below.

## What the unit of iteration is

**The unit is the PR, and `done` is per PR at its exact head.** What carries state between the
cards of one feature is not a feature object: it is the **path set** — the files the PRs touch.
Every mechanism in this repository already keys on paths (`apipe impact`, `decisions.scope_matches`,
doc-stale, co-change weights), and the diff names the path for free. A feature is therefore a path
set, and its state is a fact about that set: which paths have an unmerged PR, which have a failing
check, which have a repair with no owner.

Concretely, and this is the whole answer to "is done per-card or per-feature":

- **per card**: the card is done when its criterion's observable holds at the exact head. That is
  today's behaviour and it is correct — it is what makes a card reviewable in one sitting.
- **per feature**: the feature is done when its observable holds and **the surface is landed**.
  Not "green": *landed*. Today no card in this pipeline says that, and F-1 is the cost.

The second half is a planner obligation, not a new field: see the Decision's one-line rule. It
needs no code because the queue is directly measurable — 10 green-and-mergeable PRs, right now,
each of which is one planner action from being a thing a person uses.

## Does a card know it is part of something bigger?

**Today: partly, and in the wrong direction.** 102 of 217 cards carry a parent edge and 61 done
cards have one, so decomposition is linked. Repairs are not: the three merge-gate repair cards have
`parents=[]`, and `t_4cedd072`'s five parents are a fan-in of unrelated cards. The board can follow
a plan downward and cannot follow a defect back to its source.

**Should a feature be a first-class entity that several cards point at? No.** Two measured reasons,
one structural:

- The board already has an unused grouping column. `project_id` is NULL on every one of 217 cards.
  A missing feature entity would be the fourth empty slot next to `project_id`, `tasks.result` and
  the 116 absent `changed_files`. A field nobody fills is not identity; it is a place to look and
  find nothing.
- The identity that is actually consulted is the path, because the diff names it and every tool in
  this tree already keys on it. `docs/decisions/<key>.md` already carries `scope:`, already parsed
  by `decisions.py`, already joined to a changed path by `scope_matches()` — and that store is what
  kanban `t_096f55ec` already committed to as the trigger source. Inventing a second grouping store
  for the same path set would be two mechanisms answering one question, which is the failure this
  design is supposed to avoid.

What to do instead, at zero cost: **a repair card names the card it repairs in `parents`** (the edge
exists), and **a feature that involved a trade-off gets its `scope:` written down** in the record
that already holds the trade-off. The identity is then the path set, and the record is where the
path set is written down when someone decided something about it.

## Where the stub is caught, and why it is the card

The card, not the PR body and not CI.

- **CI cannot check it.** CI knows whether a command exits 0; it cannot know whether the command is
  the thing the person asked for. Every one of the last 20 landed PRs was green, and the two
  *wrong* ones — #54's sign-blind gate and #58's uncounted marker — were green too.
- **The PR body is too late.** It is written after the boundary is already realised in files. The
  catalog seam could only have been prevented at the moment the boundary was chosen.
- **The card is written by the planner before any work exists**, and it is the only place where "is
  this piece usable on its own" is answerable by reading rather than by building.

So the check is the criterion itself, in the two shapes from the Decision: an observable the asker
can perform, and — when the card is one of several — the consume/own line. The QA card remains the
net for what criteria miss; that is precisely how F-3 was caught, and that path demonstrably works.
What changes is what the QA card reviews *against*: not "did the work match the body" but "does
every criterion name an observable, and does any card restate a definition its parent owns".

## The trigger for the next iteration is not this record's to design

Kanban `t_096f55ec` owns trigger selection and has already decided it: a landed change re-opens only
the conditions someone wrote down before the change (a decision record's `scope:` plus a non-empty
`## Revisit when`; a `ponytail:` marker on a touched line; a dependency record whose package moved),
at most one card per landing, zero being the normal result.

**The interface between the two records, stated once so neither grows a rival:** that card decides
*which* condition emits a card and defines *done* per source. This card decides *the shape* of the
card it emits — one observable, landed, with a `parents` edge when it repairs something. Nothing
here detects anything, and nothing there says what a card must look like. One emitter, one shape.

## Sprints

The honest options, with their measured costs on this board:

- **(a) No sprints. A feature is a path set with a finish line.** Cost: no date exists, so "when is
  it finished" is answered by the observable rather than by a calendar; the finish line depends on
  someone actually exercising the surface, and today nobody is assigned to do that except the QA
  card. Nothing else changes, and nothing is added.
- **(b) Timeboxed batches — land N cards, then stop.** Cost: it adds a boundary that competes with
  the real bottleneck. The measured constraint is not throughput (38 PRs in six days with no
  calendar at all); it is that 22 PRs and 27,249 lines are already unlanded, and 10 green PRs are
  waiting on one person. A timebox would schedule new work at the same time as the merge lane that
  is already 10 deep.
- **(c) Full scrum ceremony.** Cost: every measured failure above is a seam or a landing failure.
  Points, a board ritual, a retro and a velocity number touch neither. It would also have to be
  run by the person who is already the merge bottleneck.

**Recommendation: (a).** Reason: cadence is not the missing ingredient — the board's throughput is
already ~6 PRs a day, and the two things that actually break are the seam (F-3) and the landing
(F-1). (a) addresses both by adding an obligation to work already in the pipeline rather than a
ritual around it. Revisit (b) only if janne wants a date on the outside of a feature; then the
timebox must be paired with the merge lane being kept empty, or it produces more of F-1.

**And if janne does want a batch of N, N is derived from seams, not from size:** N is the number of
places where two independently-written pieces must agree. The catalog fan-out is the measured
counter-example of counting *parts* — three parts, one seam (`state`), and the seam went into two
cards. Practically: **1 card until the feature has one observable behaviour end to end, then one
card per seam.** `max_in_progress: 1` already enforces the first half.

## The ponytail interaction

**Does `full` mode plus "the smallest change that satisfies the acceptance criteria" stack into
over-trimming? Measured: no.** The last 20 merged PRs average 909 lines, median 554, and 20 of 20
carry a test file; 6 ponytail markers exist on main and none of them sits on a surface that was
cut short. Nothing in this window looks trimmed; the diffs are large because the features are.

What the ladder does produce is different and worth naming: **8 done cards completed having shipped
nothing**, because the worker applied rung 1 at execution time and found the surface already on main
(`t_82c45945`, `t_cf8cfb4d`, `t_33e60176`, `t_223cd040`, `t_b66ccaeb`, `t_c4e23128`, plus 2 older).
Each cost a dispatch, a review and a completion for a zero-line diff. The measured cause is not
over-trimming — it is a **stale premise at decomposition**: `t_0b32d01b`'s children all found the
supply-chain work already merged by other cards. The fix belongs at intake (check the premise
against `origin/main` before routing) and not in ponytail.

**Should the Ladder stop at rung 5 for board work and not at rung 1? The conflict is already
resolved in ponytail's own text; it only needs stating.**

- Ponytail's never-simplify list includes "anything explicitly requested". **A card janne routed
  is the explicit request.** So rung 1 is already out of bounds for a routed card's *deliverable*
  — "does this need to exist at all?" is not a worker's question about the feature it was handed.
- Rung 1 remains in bounds for the *means*: don't add a dependency, a config value, an abstraction
  or a framework the card did not ask for. And rungs 2–5 (reuse, stdlib, native feature, existing
  dependency, one line) apply exactly as written to board work, which is why the median PR is 554
  lines and not 4,000.
- One addition to the worker rule, from the measurement: **when rung 1 says "this already exists",
  that is a `premise-stale` finding for the planner, not a completion.** The planner re-scopes or
  closes the card. Eight invisible zero-diff completions become one countable intake defect.

## The board's record of what shipped

The gap is real; the card's premise needs the correction above; and the cheapest fixes are, in
order:

1. **Read the column that is filled.** The completing run's `task_runs.metadata` (with `summary` on
   the run) is where the handoff actually lands — every one of the 152 done cards writes it, against
   12 that carry a `tasks.result` line. Anything that asks the
   board "what shipped" should read there, not `tasks.result`. **This is a Hermes-kernel change,
   not a agentic-pipeline change** (verified: no `apipe` command reads the board; `uxreport.py` is
   UI-only). It is janne's call, and an upstream PR if he wants it — not a card in this repo, and
   not something this record mutates.
2. **For a card whose contract is a PR URL, `changed_files` is already knowable from the PR's own
   diffstat at the exact head** — the gate already fetches the PR. No worker-written field is
   needed for the one case that matters. Also a kernel change.
3. **The part that is one sitting of janne-repo work, once this record is accepted:** one paragraph
   in `skills/pipeline-worker/SKILL.md` making the handoff's `metadata.changed_files` mandatory and
   naming `metadata` as the record of what shipped. No code, no column, no migration. The 116 cards
   with no key are then a measurable intake/worker defect instead of an unanswerable question.

## Rejected because

- **A feature entity, a roadmap, or a first-class "epic".** `project_id` is NULL on 217 of 217
  cards and 116 done cards write no `changed_files`: the board's problem is not a missing place to
  put the answer. The path set is the identity, and it is free.
- **A new column, table, or `feature:` field on cards.** Same reason, plus `docs/decisions/<key>.md`
  already holds a `scope:` that is parsed and path-joinable, and `t_096f55ec` already consumes it.
  Two stores for one path set is the rival-mechanism failure.
- **Making `done` require a merged PR inside the kernel gate.** The merge is the planner's authority
  by this pipeline's own rule, so it cannot be a precondition the worker's completion enforces; the
  honest form is the queue obligation in the Decision, which is measurable at a glance.
- **A "usability" gate in CI.** CI cannot state whether a command is the thing that was asked for.
  Every wrong-but-green landing in F-2 is the proof.
- **A second boundary rule beside *When not to stack*.** The existing rule already covers the case
  — this record applies it to intake rather than to `gh stack` — and a rival rule for the same
  boundary would be two mechanisms answering one question.
- **Full scrum.** See *Sprints*: it addresses none of the measured failures and must be run by the
  person who is the merge bottleneck.
- **A severity taxonomy, a `premise-stale` enum, or a new terminal state.** One sentence in the
  worker rule above; a new state in the kernel is a bigger change than the finding deserves.
- **Any rule that counts lines, files, or cards.** Every number in *Rejected because* that could be
  turned into a threshold had a false positive in this very window: #58 is a 36-line repair of a
  3,487-line feature and it is the more important of the two.

## Known limitations

- **`scope: "*"` matches every path.** The one record in this repo that has a scope has the broadest
  possible one; the trigger join of `t_096f55ec` will hit it on any landing. Breadth here is the
  author's choice, and the report prints the scope so a reader can see it.
- **The reference threshold is 3 concerns, and the catalog split had 3 parts.** The rule and the
  failure agree on the count and disagree on the unit; the record states the unit (seams, not
  parts) but the count is not a measurable threshold.
- **The repair edge depends on the person who files the repair card remembering.** Nothing enforces
  it; the measurement shows it is currently absent on the three cards where it mattered most.
- **F-1's remedy is a queue obligation with no enforcement.** The kernel cannot check it without the
  merged-PR precondition that is rejected above, so this record's landing half is habit plus the
  measurement's visibility.
- **`docs/doc-stale.py` (PR #41) and `docs/decisions/` still disagree.** A record declares no
  `covers:`, so a doc-stale run over `docs/` reads it as `NOFILES` and exits 1. This record adds a
  second such file. The fix belongs in the card that lands doc-stale, by exempting
  `docs/decisions/**`; do not add a fingerprint to a decision record.
- **No measurement of "usable" exists.** The classification in *The measurement* is a reading of
  diffstats, titles and file sets, not a countable test. The countable proxies are the ones this
  record uses: landed or not, green at head or not, carries a test or not.
- **The 22 open PRs make F-1 simultaneously the finding and the main risk of acting on it.** Landing
  them is planner work that competes with the record that says to land them.

## Changing it

Invariants a contributor must keep true:

- no new grouping store: the feature identity is the path set, and `docs/decisions/<key>.md`'s
  `scope:` is where it is written down when a decision exists;
- `done` stays per card at the exact head; landing is a planner obligation, never a worker
  precondition;
- the trigger stays `t_096f55ec`'s, and its emitted card carries one observable, landed, with a
  `parents` edge when it repairs something;
- nothing in this record adds a gate, a threshold, a score, or a card type;
- rung 1 governs the means and never the deliverable a routed card was asked for.

## Revisit when

This record is re-opened when the numbers in *The measurement* move, measured the same way:

- **window**: the next 20 merged PRs, or 14 days, whichever is later.
- **the loop works** if all three hold: the share of merged PRs that are repairs of surfaces landed
  within 7 days falls below a third (it is 7 of 20 today); every repair card in the window carries a
  `parents` edge to the card it repairs (it is 0 of 3 today); and no *feature* fan-out produces a
  QA finding on a definition restated by two sibling cards (it is 1 of 1 today).
- **the loop is inert** — supersede this record and keep the board as it is — if the numbers are
  unchanged: repairs stay above a third, repair cards stay unlinked, and the open-PR count stays
  above 20. Then the finding is that a rule without an owner is a comment, and the honest next step
  is the kernel-side handoff fix, not a fourth rule.
- **Revisit earlier** if the open-PR count exceeds 40, or if any PR older than 7 days is still
  green and mergeable: at that point F-1 has stopped being a leak and become the pipeline's normal
  state, and the queue obligation is not enough on its own.

## Verification

Gathered before writing this record, all read-only, on the live board and the merged branches:

```text
sqlite3 ~/.hermes/kanban/boards/pipeline/kanban.db \
  "select status,count(*) from tasks group by 1"                       # 152 done of 217
gh pr list --repo janne022/agentic-pipeline --state merged --limit 200 \
  --json number,additions,deletions,changedFiles,files,headRefName      # 38 merged, 38337/353
gh pr list --repo janne022/agentic-pipeline --state open --limit 200 \
  --json number,additions,deletions,mergeable,statusCheckRollup         # 22 open, 27249/175
git show 4d38a32faf:docs/catalog-spec.md                                # 3.6 vs 5.4 on `state`
git grep -n "ponytail:" origin/main                                     # 6 markers
```

Not verified, because nothing is built: the emitted card's own shape in practice, whether an intake
rule written into two skills changes a worker's behaviour, and the revisit numbers, which do not
exist until the window closes.

## Scope split with t_096f55ec

This record owns **the unit of iteration, the stub question, the sprint shape and the ponytail
interaction**. The sibling record `improvement-loop` (kanban `t_096f55ec`) owns **trigger selection**
and is itself still an open PR on `kanban/t_096f55ec-improvement-loop`, so neither record is on
`main` yet. The two share exactly one interface, stated in *The trigger for the next iteration*: it
decides which condition emits a card, this decides the shape the emitted card must have. Neither
record defines a mechanism for the other's question, and a third record for either would be a rival.
