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

Turn requests into durable kanban cards. The orchestrator owns decisions,
scope, and routing; workers execute. This skill supplies the decomposition and
routing contract, not permission to implement its cards.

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
4. Keep cards compact: one outcome, essential decisions, and checkable acceptance
   bullets. Target ≤500 words for ordinary code cards; link to canonical specs
   instead of copying them. Never paste logs, transcripts, repeated background, or
   generated analysis. Exceed the target only when execution needs the detail.
5. Read each created card back and verify its body, assignee, skills, contract, and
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

### 1a. Discuss substantial new design before routing

For a substantial new design, read relevant code, then discuss architecture and full-stack consequences with Janne and an architecture/full-stack peer. Bring the smallest viable recommendation and batch only consequential questions. No fixed interview or trivial questions. Record scope, decisions, exclusions, risks, and runnable checks in the existing spec mechanism; route only after Janne's explicit go-ahead. Already-agreed plans, authorized remediation, and bounded bug fixes proceed. If headless and a consequential choice remains, use `needs_input`; never guess.

### 1a. Discuss substantial new design before routing

For a substantial new design, read relevant code, then discuss architecture and full-stack consequences with Janne and an architecture/full-stack peer. Bring the smallest viable recommendation and batch only consequential questions. No fixed interview or trivial questions. Record scope, decisions, exclusions, risks, and runnable checks in the existing spec mechanism; route only after Janne's explicit go-ahead. Already-agreed plans, authorized remediation, and bounded bug fixes proceed. If headless and a consequential choice remains, use `needs_input`; never guess.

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

DECISION/judgement cards route to `planner` and run **as a room in-run**, not
dispatched: seed spike → N vantage-point consults → one adversarial pass →
synthesis posted as a comment on the card. A recorded convention, not a card
kind — no `deliberation` kind exists and none is added anywhere; no card kind
is added by documenting this. One owner skill and one example name it:

- Skill: `deliberative-recommendation` (planner profile, software-development
  skills) owns the room procedure and filters. Reference it; do not move or
  copy it here.
- Worked example: pipeline card `t_9e2c26d0`, comment thread 326–327 —
  collision probe, consults, mandatory adversarial pass (SPLIT, verbatim),
  synthesis with dissent intact; the demonstration run this section
  formalizes.

Mechanism, measured on that example (2026-09-26):

- Consults are `delegate_task` children: parallel, isolated (33s and 111s).
  With the delegate budget exhausted (measured: 2 children per one-shot run),
  fall back to `hermes -p <profile> -z "<consult prompt>"`; the cap stays 1 in
  `config.yaml`.
- Consults take ZERO board slots (must NOT be raised to run a panel). Only
  the degraded mode — consults as board cards with real `parents` fan-in — eats
  slots, and the card must state that cost.
- The card's comment thread is the durable room: seed, consults, adversarial
  pass, synthesis all post there — the room survives compaction and reclaim.
- Child summaries are consults, never verified fact; board writes stay with
  the planner.

Intake refusals (mechanical, before any consult goes out):

- Refuse a consult asking "do you agree?" — assign by vantage point; each
  consult names the question its tooling answers (backend: what
  breaks/costs/couples; researcher: outside evidence; qa: what would pass that
  should not; frontend: the user path).
- Refuse a panel whose question is already settled by executed evidence — an
  executed command's exit code, an artifact, CI on the head, or a record file
  the room would only restate is proof; the room is refused as theatre.
- The adversarial pass is mandatory, not waivable by the seed: it argues the
  OPPOSITE case at full strength and its verdict is carried verbatim into the
  synthesis. Refuse a split reported as consensus: a split is reported as a
  split, naming the claim that would resolve it.
- Refuse a synthesis that marks anything `accepted`; house defaults stay
  `status: proposed` until janne chooses.

Refusing at intake: no consult goes out, no card re-routes — the ruling is
posted on the card, and the card stays with the planner.

### 1d. Route a request to its lane

A request is not a card. One question picks the lane — **D-L1: can I write this
card's acceptance criteria without asking Janne anything?** Yes → a card with
its own contract. Needs shaping → `triage`; needs a decision → a card blocked
with `block_kind: needs_input`, naming the missing decision. **Never invent the
spec to avoid sitting in a lane.**

**D-L2** — pending decisions live in `tenant: janne-decision`, safe only on a
blocked card: the dispatcher does not filter on `tenant`, so a ready one runs.
`hermes kanban list --tenant janne-decision` is the queue; there is no
`hermes kanban edit --tenant` — set the label at `kanban_create(tenant=...)`.

**D-L3** — a decision is not a wall: tag only `needs_input`; `capability` blocks
and dependency waits are not Janne's decisions.

**D-L5** — a shipped capability gets one reference line in the profile souls
using it; asserted by `tests/skills/test_soul_references.py`.

Worked examples (request → lane → command), the answered-request rule, and the
architecture default are in `references/request-lane.md`.

### 2. Decompose by independently shippable behavior

Split the request into the smallest vertical slices, each reviewable and
verifiable in isolation: one owner, explicit inputs, a clear output. Make
sequential dependencies explicit with `parents`; parallel slices never exceed
the runtime's concurrency limit.

Settle design decisions before creating children (API shapes, schemas, naming,
compatibility, rollout order, deliberate scope). Put every decision the worker
needs into every child body — a worker cannot see sibling context, and “follow
the sibling task” is not a substitute.

### 3. Write machine-checkable cards

Card shape:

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
configuration inspection, or an explicitly described manual observation. “looks good,” “works,” and “is robust” are not definitions of
done: each bullet names
behavior, boundary, and evidence, without bundling outcomes. Acceptance text
goes in the card BODY, not only in a comment or pinned-skill context.

For every code card, set `completion_contract` to `ci.contract` (`OWNER/REPO`); non-repository work uses `local-only`. Missing or mismatched contracts are routing defects.

**No contract without evidence.** The acceptance kernel enforces required checks. Freshly verify that the base branch requires at least one check (`gh api repos/OWNER/REPO/rules/branches/<default>`; an empty `required_status_checks` list does not count), or that the gate records an `all-runs-green` fallback (every exact-head run green; no runs means missing). That fallback is not installed yet (t_7a048f1e), so currently require checks. Also verify the running install can read evidence: probe `grep -c 'actions/runs' <install>/hermes_cli/kanban_pr_acceptance.py`; a worktree is not evidence.

If either layer fails, the card is structurally unsatisfiable; route an infra fix. Never relabel it `local-only` or put false claims in the durable record. Re-check each session: an empty required-checks list and an un-updated running install have both caused failures.

### 4. Author UI journeys when UI is touched

For a user-visible change, add a Gherkin journey to the task body (or require
it as an acceptance artifact). Compact template:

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

Cover the normal path, a concrete failure, and an empty state where one can
exist. Validity and conversion rules belong to `frontend-ux` — load it and
reference them; every scenario is reachable from a testable entry point and
names a deterministic result.

### 5. Route with the binding template

Skills are first-attempt injection, not authority; a skill must exist before it
is pinned. Copy the block verbatim, replacing only bracketed values and the
decision text that belongs in the child body:

Routing templates (planner copies verbatim; `<...>` substituted per task):

- backend-worker code task: `assignee="backend-worker"`, `skills=["pipeline-worker"]`, `completion_contract="<OWNER>/<REPO>"` (must equal `ci.contract` in the repo's `.hermes/pipeline.yaml`), `parents=[<intake/feature parent>]`, body = numbered acceptance bullets, each independently verifiable.
- frontend-worker: `skills=["pipeline-worker","frontend-ux"]` (frontend-ux extends pipeline-worker, never replaces — binding from t_055d26be).
- qa-judge review task: `skills=["gatekeeper"]`.
- planner task: `skills=["pipeline-intake"]`.
- `repo-graph` is pinned only on graph build/re-index tasks (cap 2 skills per task — each pin eats the worker's context).

Before `kanban_create`: every skill name resolves in the assignee's profile,
every code card has the exact contract, `repo-graph` only on graph tasks, pins
capped at two, dependencies as real `parents` links.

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
record: each requirement maps to one card or an explicit out-of-scope note; every
child has machine-checkable acceptance bullets, explicit exclusions, and all
settled decisions in its body; UI cards have journeys covering success, failure,
and empty state with `frontend-ux` referenced for validity;
`.hermes/pipeline.yaml`/`ci.contract` is recorded or G0-only noted; the routing
block matches the role, two pins max, real parent links, and the repository
contract on every code card; a reclaim-safe retry still has enough information
in the card body to execute and verify the task.

Run `hpipe probe facts --repo . --scope <path-prefix> [--json]`; record evidence, not decisions.
