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
scope, and routing; workers execute. This skill supplies the decomposition and
routing contract, not permission to implement the cards it creates.

## When to Use

**Use when turning an issue/request into kanban tasks.**

- A feature, bug, migration, or operational change needs decomposition.
- A plan must route work to `backend-worker`, `frontend-worker`, or `qa-judge`.
- A repository has or will have `.hermes/pipeline.yaml` and needs task contracts.
- A planning card needs explicit boundaries, dependencies, and acceptance evidence.

Do not use this skill to implement, rewrite CI to make a task pass, or route a
child without its parent's settled decisions in its body.

## Prerequisites

- The request or issue and any relevant upstream card comments.
- The repository workspace, project instructions, and `.hermes/pipeline.yaml` when
  present (inspect with `read_file` and `search_files`).
- `kanban_create` for each dependency edge and task. The dispatcher and card body
  remain the durable state; chat context is not.
- `frontend-ux` when a task touches user-visible behavior (Gherkin contract and
  validity rules; do not restate those rules here).

## How to Run

1. Read the card, request, issue, and repository instructions before designing cards.
2. Write decisions, boundaries, and independently verifiable acceptance criteria in
   every child body.
3. Create cards with the routing block below and every code card's `## Merge
   criteria` + `planner merges after verdict`, preserving explicit `parents` links.
4. Read each created card back and verify its body, assignee, skills, contract, and
   dependencies — complete only when every planned card exists with its contract.

## Intake Procedure

### 1. Discover the repository contract

Start at the repository root. Read `AGENTS.md` and other project instructions, then
read `.hermes/pipeline.yaml` if it exists. Record its `ci.contract`, declared gates,
and required checks. If there is no manifest, use the defaults: G0-only is a valid
day-one state, not a reason to invent lint, test, or build commands; `hpipe init`
is only a proposal — inspect its output before routing work.

Inspect existing code, tests, and interfaces before choosing task boundaries. A task
must name the contract it changes and the paths or components it is allowed to
touch — never another project's topology or a sibling worker's context.

### 1b. Settle the dependency route before decomposition

For every task that would add a package not already in the repository, settle the
route first — the planner asks, Janne decides, then the cards say so. Do not pick
a package and proceed: a recommendation is not permission (see the
`dependency-adoption` skill).

Trigger: any task in the plan would add a dependency that is not already declared
in the repository's manifests (`pyproject.toml`/`uv.lock` for Python,
`package.json`/`pnpm-lock.yaml` for npm — both grammars in the same breath:
backend and frontend follow the same gate). Ask once per feature, not once per
package: a feature that needs three new packages is one decision with three rows.

Do the research before asking: pull at least two candidates per ecosystem and
record their popularity evidence — npm weekly downloads from
`api.npmjs.org/downloads/point/last-week/<name>` — then record the proposal in
`.hermes/deps/<slug>.json`. A proposal without a record whose `popularity.state`
is filled in is incomplete, and this step is over only when the record exists.

`popularity.state` has exactly three values:

- `popular` — above the manifest's configured threshold;
- `below-threshold` — real evidence, but under the configured count;
- `unverified` — no trustworthy count (brand-new or private package). Never
  silently upgrade it to `popular`: state it, and let Janne decide.

The thresholds are configured policy in the manifest, not facts; wherever a count
appears in a card, say which configuration produced it.

Then ask Janne exactly once for the whole feature, presenting both routes as
legitimate, neither framed as the default winner:

- `package` — costs: a supply-chain surface, a version bump, a cooldown
  constraint, and a maintainer to rely on;
- `self_implemented` — costs: the code and its tests are yours forever.

Write the answer down in the kanban card body and the eventual PR body — not only
into chat (a decision that only existed in a session is not a decision, and a
retry cannot re-ask). Toolchain defaults live in the manifest's `conventions:`
block — the single source of truth; do not restate defaults in prose. If absent,
detect the toolchain from the repository and report missing conventions rather
than inventing them.

### 1c. Pend a DECISION card to the deliberation lane

DECISION/judgement cards route to `planner` and are run by the planner **as a room
in-run**, not dispatched to a worker: seed spike → N vantage-point consults → one
adversarial pass → synthesis posted as a comment on the card. This is a documented
convention, not a card kind — the convention is the mechanism: no `deliberation`
kind exists and none is added anywhere; no card kind is added by drafting docs.
One owner skill and one worked example name the convention:

- Skill: `deliberative-recommendation` (the planner profile's software-development
  skills) owns the room's procedure: seed spike → vantage-point consults →
  adversarial pass → synthesis; its vantage-point table, noise and false-claim
  filters, and measured-vs-argued labelling are defined there. Reference it by
  name; do not move or copy it here.
- Worked example: the pipeline board card `t_9e2c26d0`, comment thread 326–327 —
  seed collision probe → backend-worker + researcher consults → mandatory
  adversarial pass (verdict SPLIT, delivered verbatim) → synthesis with dissent
  intact — the demonstration run this section formalizes.

Mechanism, as measured on the worked example:

- Consults are `delegate_task` children: parallel, isolated, synchronous return
  (33s and 111s). When the delegate budget is exhausted (measured: 2 children
  per one-shot run), the fallback channel is `hermes -p <profile> -z "<consult
  prompt>"` — isolated fresh context, verified on the demonstration run.
- Consults take ZERO board slots: `kanban.max_in_progress` is 1 on this board
  (`config.yaml`) and must NOT be raised to run a panel. Only the degraded mode —
  consults as board cards with real `parents` fan-in to the synthesis — eats
  slots, and the card must state that cost.
The comment thread on the DECISION card is the durable room, so the room survives
compaction and reclaim: seed, consults, adversarial pass, and synthesis all post
there (the surfaced, verified state; chat is not). Child summaries are consults —
one input each, never verified fact. Board writes stay with the planner.

Intake refusals (mechanical, before any consult goes out):

- Refuse a consult asking "do you agree?" — assign consults by vantage point;
  each consult names the question its tooling actually answers (backend: what
  breaks/costs/couples; researcher: outside evidence with citations; qa: what
  would pass that should not; frontend: the user path).
- Refuse a panel whose question is already settled by executed evidence — the
  room is refused as theatre: a card whose proof is an executed command's exit
  code, an attached artifact, CI on the exact head, or a record file the room
  would only restate.
- The adversarial pass is mandatory and not waivable by the seed. Refuse a
  synthesis with no adversarial pass recorded on the card; the pass argues the
  OPPOSITE case at full strength, and its verdict (WIN/LOSE/SPLIT) is carried
  verbatim into the synthesis even when it loses. Refuse a synthesis that reports
  a split as consensus — a split is reported as a split, naming the claim that
  would resolve it. Refuse a synthesis that marks anything `accepted`: house
  defaults stay `status: proposed` until janne chooses.

Refusing at intake means: no consult is sent and no card re-routes — the ruling
is posted on the card, and the card stays with the planner.

### 1d. Route a request to its lane

A request is not a card. One question picks the lane — **D-L1: can I write this
card's acceptance criteria without asking Janne anything?** Yes → a card with its
own contract (the rest of this skill). No, and it needs shaping → `triage`. No, and
it needs a decision → a card blocked with `block_kind: needs_input`, naming the
missing decision. **Never invent the spec to avoid sitting in a lane.**

**D-L2** — pending decisions live in `tenant: janne-decision`, safe only on a blocked
card (the dispatcher does not filter on `tenant`, so a ready one still runs).
`hermes kanban list --tenant janne-decision` is the queue; there is no
`hermes kanban edit --tenant` — the label is set at `kanban_create(tenant=...)`.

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
parallel, but never exceed the runtime's concurrency limit. The orchestrator
settles design decisions before creating children: API shapes, schema changes,
naming, compatibility promises, rollout order, and whether a change is a
deliberate scope expansion. Put every decision the worker needs into every child
body — a worker cannot see sibling context.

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

## Verification
<exact commands or probes the worker will run; CI remains authority>

## Merge criteria
ready-to-merge = PR open && CI green at head && verdict posted && planner confirms clean mergeable
```

The `## Merge criteria` line and the `planner merges after verdict` acceptance item
are mandatory in every code card body: a card whose PR never reaches
verdict-or-merged state is **not done** — a verdict is a handoff to the planner,
who owns the merge. No review routed: the body says `no review routed` plainly —
the planner decides from what the body says.

Every acceptance item must be independently verifiable by a test, static check,
configuration inspection, or an explicitly described manual observation. “looks good,”
“works,” and “is robust” are not definitions of done — a bullet names the behavior,
boundary, and evidence, and does not bundle outcomes into one vague sentence.
Put the acceptance text in the card BODY, not only in a comment or in pinned-skill
context.

For every code card, set `completion_contract` to the repository's `ci.contract`
(`OWNER/REPO`). For non-repository work use `local-only`. The inverse rule: any
card that does not produce a PR — sweeps, decision/judgement cards, PR-ledger
bookkeeping — gets `local-only` at intake, not `OWNER/REPO`, because the
`OWNER/REPO` contract demands `metadata.published_pr` that such a card can never
satisfy. A missing or mismatched contract is a routing defect, not something for
a worker to repair.

**No contract without an evidence rule — `OWNER/REPO` alone is not the contract.**
The acceptance kernel (`hermes_cli/kanban_pr_acceptance.py`) enforces *required*
checks, so pin the contract only when one of these held at intake time, freshly
verified this session:

1. The repo's base branch requires at least one check:
   `gh api repos/OWNER/REPO/rules/branches/<default>` — a ruleset with
   `required_status_checks: []` does not count. **Or** the gate's
   `all-runs-green` fallback policy (recorded in the receipt): every workflow run
   at the exact head green; no run at the head is `missing`, not a pass.
2. The **running install** can read check evidence. A fine-grained PAT gets 403
   on `repos/…/commits/<sha>/check-runs` and Actions writes no legacy commit
   status, so the gate falls back to the Actions API. Verify the fallback exists
   in the **running install**, never in a worktree:
   `grep -c 'actions/runs' <install>/hermes_cli/kanban_pr_acceptance.py`.

If either layer fails, the card is structurally unsatisfiable no matter how green
it is: route the infrastructure fix as its own card, and say plainly in the card
body which layer blocks it. Never tell a worker to relabel a blocked card to
`local-only` to get a green completion — that writes a false claim into the
durable record.

Both layers must be re-checked every session ("re-check each session"), and both
blocker shapes have already bitten once: (a) the
empty required-checks list, and (b) a fix merged on an upstream branch but not
landed in the **running install** — a `grep` against a worktree lies about the
live gate.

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
belong to `frontend-ux`; load it rather than copying or inventing a parallel
checklist. Every scenario must be reachable from a testable entry point and name a
deterministic result.

### 5. Route with the binding template

Skills are first-attempt injection, not authority. Use the following block copied
verbatim; replace only the bracketed values and the decision text that belongs in
the child body:

Routing templates (planner copies verbatim; `<...>` substituted per task):

- backend-worker code task: `assignee="backend-worker"`, `skills=["pipeline-worker"]`, `completion_contract="<OWNER>/<REPO>"` (must equal `ci.contract` in the repo's `.hermes/pipeline.yaml`), `parents=[<intake/feature parent>]`, body = numbered acceptance bullets, each independently verifiable.
- frontend-worker: `skills=["pipeline-worker","frontend-ux"]` (frontend-ux extends pipeline-worker, never replaces — binding from t_055d26be).
- qa-judge review task: `skills=["gatekeeper"]`.
- planner task: `skills=["pipeline-intake"]`.
- `repo-graph` is pinned only on graph build/re-index tasks (cap 2 skills per task — each pin eats the worker's context).

Before calling `kanban_create`, verify that every skill name resolves in the
assignee's profile, every code card has the exact contract, and each graph task is
the only kind that receives `repo-graph`; keep the pin list at no more than two
skills, and dependencies as real `parents` links, not prose.

## Pitfalls

- A broad “build the feature” card hides scope and makes every failure subjective.
- Copying a plan comment into a parent does not give a child sibling context; repeat
  the decisions in the child body.
- Pinned skills are first-attempt insurance: pinning evaporates on reclaim.
  Acceptance criteria and the execution contract must remain in the card body so a
  retry can execute without the first-turn skill list; tiers 2/3
  (`completion_contract`, pipeline guard) must stand alone.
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
- every child has machine-checkable acceptance bullets, explicit exclusions, and
  all settled decisions in its body;
- UI cards have journeys covering success, failure, and empty state, and
  reference `frontend-ux` for validity;
- `.hermes/pipeline.yaml`/`ci.contract` is recorded, or G0-only is explicitly noted;
- the routing block matches the role, the maximum of two pins, real parent links,
  and the repository contract on every code card;
- each code card body carries `## Merge criteria` + `planner merges after
  verdict`, or plainly states `no review routed` where no review is routed;
- a reclaim-safe retry has enough information in the card body to execute and
  verify the task.
