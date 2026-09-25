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
route a child without carrying the parent's settled decisions into its body.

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

## Verification
<exact commands or probes the worker will run; CI remains authority>
```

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
- a reclaim-safe retry would still have enough information in the card body to
  execute and verify the task.
