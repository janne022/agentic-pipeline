---
name: pipeline-intake
description: "Use when turning an issue/request into kanban tasks."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Planning, Kanban, Intake, Acceptance, Routing]
    related_skills: [gatekeeper]
---

# Pipeline Intake Skill

Turn an issue or request into durable kanban cards. The orchestrator owns decisions,
scope, and routing; workers execute. This skill supplies the decomposition and routing
contract, not permission to implement the cards it creates.

## When to Use

**Use when turning an issue/request into kanban tasks.**

- A feature, bug, migration, or operational change needs decomposition.
- A plan must route work to `backend-worker`, `frontend-worker`, or `qa-judge`.
- A repository has or will have `.hermes/pipeline.yaml` and needs task contracts.
- A planning card needs explicit boundaries, dependencies, and acceptance evidence.

Do not use this skill to perform implementation, rewrite CI to make a task pass, or
route a child without its parent's settled decisions in its body.

## Prerequisites

- The request or issue and any relevant upstream card comments.
- The repository workspace, project instructions, and `.hermes/pipeline.yaml` when
  present. Use `read_file` and `search_files` to inspect them.
- `kanban_create` for each dependency edge and task. The dispatcher and card body
  remain the durable state; chat context is not.
- `frontend-ux` when a task touches user-visible behavior. Load it for the Gherkin
  contract and its validity rules; do not restate those rules here.

## How to Run

1. Read the card, request, issue, and repository instructions before designing cards.
2. Write decisions, boundaries, and independently verifiable acceptance criteria in
   every child body.
3. Create cards with the routing block below, preserving explicit `parents` links.
4. Read each created card back and verify its body, assignee, skills, contract, and
   dependencies. The procedure is complete only when every planned card exists and
   contains its own contract.

## Intake Procedure

### 1. Discover the repository contract

Start at the repository root. Read `AGENTS.md` and other project instructions, then
read `.hermes/pipeline.yaml` if it exists. Record its `ci.contract`, declared gates,
and required checks. If there is no manifest, use the defaults: G0-only is a valid
day-one state, not a reason to invent lint, test, or build commands. Use `hpipe init`
only as a proposal; inspect its output before routing work.

Inspect existing code, tests, and interfaces before choosing task boundaries. A task
must name the contract it changes and the paths or components it is allowed to touch.
Do not rely on another project's topology or a sibling worker's context.

### 1b. Settle the dependency route before decomposition

For every task that would add a package not already in the repository, settle the
route first — the planner asks, Janne decides, and then the cards say so. Do not
pick a package and proceed. A recommendation is not permission (see the
`dependency-adoption` skill); this step extends that rule earlier in time: the
feature's implementation does not start before the route is chosen, because
choosing late is what produces the rework.

Trigger: any task in the plan would add a dependency that is not already declared
in the repository's manifests (`pyproject.toml`/`uv.lock` for Python,
`package.json`/`pnpm-lock.yaml` for npm — both grammars in the same breath:
backend and frontend follow the same gate). Ask once per feature, not once per
package: a feature that needs three new packages is one decision with three rows.

Do the research before asking, with evidence for every candidate, not only the
favourite. For each ecosystem pull at least two candidates and record their
popularity evidence: Python weekly downloads from the PyPI JSON API
(`pypistats.org`/`pypi.org/pypi/<name>/json`), npm weekly downloads from
`api.npmjs.org/downloads/point/last-week/<name>`. Then record the proposal in
`.hermes/deps/<slug>.json`. A proposal without a record whose `popularity.state`
is filled in is incomplete, and this step is over only when the record exists.

`popularity.state` has exactly three values:

- `popular` — above the manifest's configured threshold;
- `below-threshold` — real evidence, but under the configured count;
- `unverified` — no trustworthy count (brand-new or private package). Never
  silently upgrade `unverified` to `popular`: state it, and let Janne decide.

The thresholds are configured policy in the manifest, not facts; wherever a count
appears in a card, say which configuration produced it.

Then ask Janne exactly once for the whole feature, presenting both routes as
legitimate neither framed as the default winner:

- `package` — costs: supply-chain surface, a dependency bump, the cooldown
  constraint, and a maintainer to rely on;
- `self_implemented` — costs: the code and its tests are yours forever.

Write the answer down: the chosen route, the reason, and Janne's answer go into
the kanban card body and the eventual PR body — not only into chat. Work does
not start before the answer lands; a decision that only existed in a session is
not a decision, and a retry cannot re-ask. Toolchain defaults (e.g. pnpm, uv,
aspire) live in the manifest's `conventions:` block — reference it as the single
source of truth; do not restate defaults in prose here. If the block is absent,
the honest fallback is: detect the toolchain from the repository and report
missing conventions rather than inventing them.

Micro-example: an HTML extractor (PyPI) and a data grid (npm) are the same
question — research two candidates, record both with `popularity.state`, ask
once with both costs, write the answer into the card body.

### 1c. Pend a DECISION card to the deliberation lane

DECISION/judgement cards route to `planner` and are run by the planner **as a room
in-run**, not dispatched to a worker: seed spike → N vantage-point consults → one
adversarial pass → synthesis posted as a comment on the card. This is a documented
convention, not a card kind — the convention is the mechanism. No new card kind
is introduced: no `deliberation` kind exists and none is added anywhere; no
card kind is added by documenting this. One owner skill and one worked
example name the convention:

- Skill: `deliberative-recommendation` (the planner profile's
  software-development skills). It owns the room's procedure: seed spike →
  vantage-point consults → adversarial pass → synthesis; its vantage-point
  table, noise and false-claim filters, and measured-vs-argued labelling are
  defined there. Reference it by name; do not move or copy it here.
- Worked example: the pipeline board card `t_9e2c26d0`, comment thread 326–327 —
  seed collision probe → backend-worker + researcher consults → mandatory
  adversarial pass (verdict SPLIT, delivered verbatim) → synthesis with dissent
  intact. That thread is the demonstration run this section formalizes.

Mechanism, as measured on the worked example (2026-09-26):

- Consults are `delegate_task` children: parallel, isolated, synchronous return
  (both consults returned in 33s and 111s). When the delegate budget is
  exhausted (measured: 2 children per one-shot run), the fallback channel is
  `hermes -p <profile> -z "<consult prompt>"` — isolated fresh context, verified
  working on the demonstration run.
- Concurrency: consults take ZERO board slots. `kanban.max_in_progress` is 1 on
  this board (`config.yaml`) and must NOT be raised to run a panel. Only the
  degraded mode — consults as board cards with real `parents` fan-in to the
  synthesis — eats slots, and the card must state that cost.
- The comment thread on the DECISION card is the durable room, so the room
  survives compaction and reclaim: seed, consults, adversarial pass, and
  synthesis all post there (the surfaced, verified state; chat is not).
- Child summaries are consults — one input each, never verified fact. Board
  writes stay with the planner.

Intake refusals (mechanical, before any consult goes out):

- Refuse a consult asking "do you agree?" — assign consults by vantage point;
  each consult names the question its tooling actually answers (backend: what
  breaks/costs/couples; researcher: outside evidence with citations; qa: what
  would pass that should not; frontend: the user path).
- Refuse a panel whose question is already settled by executed evidence — the
  room is refused as theatre. Today that means: a card whose proof is an
  executed command's exit code, an attached artifact, CI on the exact head, or
  a record file the room would only restate.
- The adversarial pass is mandatory and not waivable by the seed. Refuse a
  synthesis with no adversarial pass recorded on the card; the pass argues the
  OPPOSITE case at full strength, and its verdict (WIN/LOSE/SPLIT) is carried
  verbatim into the synthesis even when it loses. Refuse a synthesis that
  reports a split as consensus — a split is reported as a split, naming the
  claim that would resolve it.
- Refuse a synthesis that marks anything `accepted`. House defaults stay
  `status: proposed` until janne chooses.

Refusing at intake means: no consult is sent and no card re-routes — the ruling
is posted on the card, and the card stays with the planner.

### 1d. Route a request to its lane

A request is not a card. One question picks the lane — **D-L1: can I write this
card's acceptance criteria without asking Janne anything?** Yes → a card with its
own contract (the rest of this skill). No, and it needs shaping → `triage`. No, and
it needs a decision → a card blocked with `block_kind: needs_input`, naming the
missing decision. **Never invent the spec to avoid sitting in a lane.**

**D-L2** — pending decisions live in `tenant: janne-decision`, safe only on a blocked
card: the dispatcher does not filter on `tenant`, so a ready one still runs.
`hermes kanban list --tenant janne-decision` is the queue. There is no
`hermes kanban edit --tenant`; the label is set at `kanban_create(tenant=...)`.

**D-L3** — a decision is not a wall: tag only `needs_input`. A `capability` block and
a dependency wait are not Janne's decisions.

**D-L5** — a shipped capability gets one reference line in the profile souls that use
it; asserted by `tests/skills/test_soul_references.py`.

Worked examples (request → lane → command), the answered-request rule, and the
architecture default are in `references/request-lane.md`.

### 2. Decompose by independently shippable behavior

Split the request into the smallest vertical slices that can each be reviewed and
verified. Each child gets one owner, explicit inputs, and a clear output. Make
sequential dependencies explicit with `parents`; independent slices may run in
parallel, but never exceed the runtime's concurrency limit.

The orchestrator settles design decisions before creating children: API shapes,
schema changes, naming, compatibility promises, rollout order, and whether a change
is a deliberate scope expansion. Put every decision the worker needs into every
child body, because a worker cannot see sibling context. Do not write “follow the
sibling task” or “use the previous decision” as a substitute.

### 3. Write machine-checkable cards

Use this shape for each child:

```text
## Goal
<one observable outcome, tied to the issue/request>

## Inputs and decisions
<settled interfaces, schemas, names, constraints, and relevant paths>

## Out of scope
<explicit files, behaviors, migrations, and follow-up work excluded>

## Acceptance
- [ ] <specific observable condition and how it will be checked>
- [ ] <failure, boundary, or regression condition and its check>
- [ ] <required docs/config/test artifact and its check>
- [ ] planner merges after verdict (code cards; verdict alone is not done)

## Merge criteria
ready-to-merge = PR open && CI green at head && verdict posted && planner confirms clean mergeable
```

Every code card body carries the `## Merge criteria` line plus the
`planner merges after verdict` acceptance item. A card whose PR is opened but
never reaches verdict-or-merged state is **not done** — a review verdict alone
completes the card only for review cards, and the verdict is a handoff to the
planner, who owns the merge. If no review is routed (the worker has no
reviewer), the card body states that plainly: `no review routed` — the planner
decides from what the body says, not from the absence of a reviewer on the
board. This is an intake contract written into the body, not a checker rule:
the acceptance checker and `mergedecide.py` are unchanged.

Every acceptance item must be independently verifiable by a test, static check,
configuration inspection, or an explicitly described manual observation. “looks good,”
“works,” and “is robust” are not definitions of done. A bullet must identify
the behavior, boundary, and evidence; do not bundle several outcomes into one vague
sentence. Put the acceptance text in the card BODY, not only in a comment or in
pinned-skill context.

For every code card, set `completion_contract` to the repository's `ci.contract`
(`OWNER/REPO`). For non-repository work use `local-only`. A missing or mismatched
contract is a routing defect, not something for a worker to repair.

### 4. Author UI journeys when UI is touched

For a user-visible change, add a Gherkin journey to the task body (or require the
worker to add it as an acceptance artifact). Use this compact template:

```gherkin
Feature: <user capability>
  Scenario: <observable success>
    Given <precondition and data>
    When <one user action>
    Then <observable result>

  Scenario: <failure>
    Given <precondition>
    When <action that fails>
    Then <specific error or recovery behavior>

  Scenario: <empty state>
    Given <no matching data>
    When <the same view is opened>
    Then <explicit empty-state behavior>
```

Cover the normal path, a concrete failure/rejection, and an empty or zero-result
state where the feature can produce one. The validity rules and conversion rule
belong to `frontend-ux`; load that skill and reference them rather than copying or
inventing a parallel checklist. Every scenario must be reachable from a testable
entry point and name a deterministic result.

### 5. Route with the binding template

Skills are first-attempt injection, not authority. A skill must exist before it is
pinned. Use the following block copied verbatim; replace only the bracketed values
and the decision text that belongs in the child body:

Routing templates (planner copies verbatim; `<...>` substituted per task):

- backend-worker code task: `assignee="backend-worker"`, `skills=["pipeline-worker"]`, `completion_contract="<OWNER>/<REPO>"` (must equal `ci.contract` in the repo's `.hermes/pipeline.yaml`), `parents=[<intake/feature parent>]`, body = numbered acceptance bullets, each independently verifiable.
- frontend-worker: `skills=["pipeline-worker","frontend-ux"]` (frontend-ux extends pipeline-worker, never replaces — binding from t_055d26be).
- qa-judge review task: `skills=["gatekeeper"]`.
- planner task: `skills=["pipeline-intake"]`.
- `repo-graph` is pinned only on graph build/re-index tasks (cap 2 skills per task — each pin eats the worker's context).

Before calling `kanban_create`, verify that every skill name resolves in the
assignee's profile, every code card has the exact contract, and each graph task is
the only kind that receives `repo-graph`. Keep the pin list at no more than two
skills. Dependencies are real `parents` links, not prose.

## Pitfalls

- A broad “build the feature” card hides scope and makes every failure subjective.
- Copying a plan comment into a parent does not give a child sibling context; repeat
  the decisions in the child body.
- Pinned skills are first-attempt insurance: pinning evaporates on reclaim. The
  pinning caveat is load-bearing: acceptance criteria and the execution contract
  must remain in the card body so a retry can execute without the first-turn skill
  list. Tiers 2/3 (`completion_contract` and the pipeline guard) must stand alone.
- A missing `.hermes/pipeline.yaml` means honest defaults and G0-only coverage, not
  invented commands. `contract_drift` is only valid when a committed spec and a real
  generator exist.
- A UI page description is not a journey. Include the failure and empty-state paths
  and keep the `frontend-ux` validity rules in their owning skill.
- Pinning a skill that is not installed silently provides no protection. Verify the
  target profile before creating the card.
- Do not route review as a sibling that can finish before its implementation. Link
  implementation tasks as parents of the review task.
- Do not widen scope to make a future task convenient. Record a follow-up instead.

## Verification

Before declaring intake complete, read every created card with `kanban_show` and
record the following:

- every issue/request requirement maps to one card or an explicit out-of-scope note;
- every child has machine-checkable acceptance bullets, explicit exclusions, and all
  settled decisions in its body;
- UI cards have journeys covering success, failure, and empty state, and reference
  `frontend-ux` for validity;
- `.hermes/pipeline.yaml`/`ci.contract` is recorded, or G0-only is explicitly noted;
- the routing block matches the role, the maximum of two pins, real parent links,
  and the repository contract on every code card;
- every code card body has the `## Merge criteria` ready-to-merge line and the
  `planner merges after verdict` acceptance item — or, where no review is
  routed, the plain `no review routed` statement instead of nothing;
- a reclaim-safe retry would still have enough information in the card body to
  execute and verify the task.
