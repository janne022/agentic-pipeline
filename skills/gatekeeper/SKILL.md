---
name: gatekeeper
description: "Use when reviewing PR acceptance before completion."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Review, Acceptance, CI, Kanban, GitHub]
    related_skills: []
---

# Gatekeeper Skill

Gatekeeper is the review authority for a pipeline task. It turns the task card's
acceptance criteria into independently reproduced evidence before work is completed
or a pull request is merged. It owns acceptance verification, exact-head CI, the
enforcement checklist, and the review-to-merge transition; it does not own general
code-review technique or a worker's implementation procedure.

Load the existing `incoming-pr-review`, `requesting-code-review`, and
`pipeline-worker` skills for their respective procedures. Reuse those procedures;
do not copy their content into this manual.

## When to Use

Trigger: **Use when reviewing a PR or verifying a task's acceptance criteria before
completion.**

- A PR or task is ready for independent review, approval, rework, or completion.
- You must decide whether work satisfies its card before calling `kanban_complete`.
- A required CI check is red, stale, missing, or allegedly bypassed.
- A diff touches review boundaries such as workflows or manifest gate declarations.

Do not use this as a substitute for a worker's test-first implementation loop, a
general review checklist, or UI design guidance.

## Prerequisites

- The current task is available through `kanban_show`; the target task id must be
  known before reviewing another task's transition.
- The repository and branch are available through `terminal` in the task workspace.
- GitHub CLI (`gh`) is authenticated when the target has an `OWNER/REPO`
  `completion_contract`; do not treat local success as CI authority.
- A valid PR/task target exists. A summary, a green badge from another commit, or an
  implementer's statement is not a target.

## How to Run

Use the `kanban_*` tools for board transitions and `terminal` for repository/GitHub
inspection. On a review, call `kanban_show` first, then read the target task's body,
parent handoffs, and comments. Keep the task id explicit in every transition.

## Review Loop

1. Read the target card with `kanban_show`; extract every acceptance criterion and
   its dependencies. The card body is the contract. A completion summary, reviewer
   note, or agent claim is a claim, not evidence.
2. Establish the review scope from the current PR head (`gh pr view ... --json
   headRefOid,baseRefName,state,mergeable,mergeStateStatus`) and inspect the actual
   diff from the base to that SHA. A changed file list without content proves nothing.
   The review scope MAY be bounded by `hpipe impact <changed path>` output when the
   diff's closure is available; criteria outside the closure are still fair game for
   the reviewer — the bound is advisory, never a gate.
3. For each criterion, write a positive or negative result and the command or DOM
   observation that settles it. Criteria that are not independently checkable are
   findings; do not tick them merely because the author listed them.
4. Run the repository's declared gates and the relevant behavioral probes. For UI,
   use the journey and DOM/accessibility-tree checks in `frontend-ux`; a screenshot or
   visual impression is not proof. Compare failures on the base when attribution is
   uncertain.
5. Verify CI on the exact head SHA. Confirm required names and conclusions, not a
   green aggregate from an earlier commit. Check mergeability and branch state at
   that same revision.
6. Check the enforcement checklist below, including completion-contract equality,
   workflow-change approval, and kill-switch disclosure.
7. Post the delegated review as a PR comment, or use `kanban_request_review` to
   delegate it. The comment is the durable record; a chat-only verdict is not a
   review. Include the reviewed SHA, each criterion's evidence, every ask, and any
   unverified finding explicitly.
8. If a criterion fails, call `kanban_request_changes` with concrete required
   changes. Do not approve, complete, force-complete, or merge while a required
   criterion or gate is unresolved.
9. On approval, state in the review comment that the PR is **ready-to-merge**
   under the card's `## Merge criteria` (PR open, CI green at the exact head, a
   verdict posted, and the diff cleanly mergeable). The merge itself belongs to
   the **planner**, not you. If the card's body routes a merge decision, the
   planner runs it mechanically with
   `hpipe merge-decision --repo <o/r> --pr <n>` (repo `janne022/hermes-pipeline`
   or the target repo). It prints `mergeable`, `not yet`, or `blocked` with live,
   per-condition evidence at the exact head SHA — the same five conditions this
   skill's review loop checks (required contexts at the head, a non-author review
   comment citing that head, mergeability, the gate ladder against the real PR
   diff, PR body headings). If it says `not yet`, name the returned unmet
   conditions; do not hand-write a second merge checklist. If it says
   `mergeable`, `hpipe merge-exec --repo <o/r> --pr <n> --confirm` performs the
   rebase-merge (never a merge commit and never a squash), re-checks the verdict
   immediately before acting, asserts from a throwaway worktree that the branch
   still merges, and asserts the resulting default-branch state. Verify its
   printed landed SHA, then call `kanban_complete` with a structured summary and
   metadata. If the task remains in a review lane, use the appropriate review
   transition rather than silently completing it.
10. Two things are the human's and the executor's, not the reviewer's and not
   yours to assume. **D-M2:** a diff touching `.github/workflows/**` or the
   manifest `gates:` block is refused unless @user has approved it
   out-of-band; only then pass `--workflows-change-approved`, and only on his
   say-so — never because the PR looked fine. **D-M5:** merges are one at a
   time per repo, ordered by card priority then oldest-ready, and each merge
   re-asserts its own conflict-free state from a throwaway worktree rather
   than trusting the previous merge's. Do not batch merges.

Each step is complete only when its evidence is recorded in the PR comment or task
handoff; a description of intended work never satisfies a criterion.

## Review Convergence (hard rule)

A review loop must terminate. A **round** is one posted review verdict on the PR;
the cap below is 3 rounds, no exceptions:

- **Blocking = the artifact contradicts its own claims.** A declared cap the
  payload ignores, a classifier that misreports, a verdict citing a head that no
  longer exists: these cannot ship because the thing lies about itself. Findings
  of the form "it would be better if" — missing views, style, naming, extra
  surface — are **advisory by default**, never blocking.
- **Round cap 3.** The cap governs *findings*. Always blocking at any round: any
  required gate or acceptance criterion that is not satisfied, red or stale-head
  CI, and any finding where the artifact contradicts its own claims. From a
  re-review beyond round 2, the reviewer may also block on (a) a prior finding
  not actually fixed, verified by execution, or (b) the fix introducing a new
  defect. Every other remaining finding is converted to a follow-up task card
  (created at verdict time, parented to the feature's card) and the review
  approves. A self-contradiction found at round 3+ cannot be repaired into a
  consistent state on this branch: block, and escalate to a human with
  `kanban_block`.

Rationale: a thorough reviewer asked to break a fat diff will always find one
more thing; without a cap the loop is non-convergent by construction and the
cost is measured in days, not rounds. "Improve later" is a ticket created at
ship time, not a vague intention.

## CI Verification

The canonical C1 names are exact strings. The generic set is:

`g0-laziness`, `secrets`, `db-guard`, `pr-checklist`, `supply-chain`,
`decision-citation`.

The declared set is:

`lint`, `typecheck`, `unit`, `build`, `contract-drift`, `contract-orphans`,
`e2e`.

Only a declared gate that the repository actually configures is required for that
repository; a check omitted from the manifest is not silently treated as passing.
For the target PR, resolve its exact `headRefOid`, list the check runs for that SHA,
and require every applicable required check to be `completed/success` (or the
repository's documented equivalent). A stale head is not green: rebase/update the
branch and wait for a new SHA, then re-evaluate all criteria. Never approve an
outdated green or infer a missing check from a branch-level aggregate.

The canonical ladder is `g0-laziness -> secrets -> db-guard -> pr-checklist ->
supply-chain -> decision-citation -> lint -> typecheck -> unit -> build ->
contract-drift -> contract-orphans -> e2e`; the
order is evidence and review context, not permission to skip a configured gate.

## Red-CI Recovery (R1–R3)

Apply these paths in order; record which one applies and why:

- **R1 — fix-forward (preferred):** keep the same branch, add normal fix commits,
  and let CI run on the new head. A force-push of an already evaluated head is
  forbidden: it destroys the SHA-bound evidence. Preserve the original failed run
  and new-head run in the review record.
- **R2 — one infrastructure re-run:** if the failure is plausibly infrastructure
  (runner outage, flaky external service, transient setup), re-run the failed job
  exactly once. A second failure is a real failure, so return to R1. Never use a
  third re-run as a substitute for diagnosis.
- **R3 — fresh task:** if the branch is a dead end, close the PR without merging,
  do not complete the task, and create a new task with a new branch. Preserve the
  closed PR and the original evidence for the replacement task.

Always forbidden: force-completing red work, merging red work, editing CI or gate
files merely to make a failing check pass, and treating a stale green run as current.
A workflow or manifest-gates change is a controlled exception described by G-E3, not
a bypass.

## Enforcement Checklist

Before approval, inspect the task metadata, manifest, and diff for these items:

- **G-E2 — contract equality:** for every code task, its `completion_contract` equals
  the repository's `ci.contract` from `.hermes/pipeline.yaml`. Reject a missing,
  misspelled, or different contract; `local-only` is valid only for genuinely
  non-repository work, and any card that does not produce a PR — sweeps,
  decision/judgement cards, PR-ledger bookkeeping — must carry `local-only`, not
  `OWNER/REPO`. Record the exact values compared.
- **G-E3 — workflow/gates approval:** any diff touching `.github/workflows/**` or the
  manifest `gates:` section requires out-of-band janne confirmation recorded as
  `workflows_change_approved: true` before merge. Without that durable approval,
  return the PR with the approval requirement named. Do not infer consent from a
  normal CI run or from the author's claim.
- **R-O4 — kill-switch disclosure:** if a run or evidence record uses
  `PIPELINE_GUARD_DISABLE=1`, flag it in the review. Record the bypass and require
  the compliant rerun or an explicit human decision; a disabled guard never proves
  green enforcement.
- **Review authority:** confirm the delegated reviewer is not the artifact's
  author, and confirm the review artifact is a PR comment, not merely a dispatch or
  completion message.

Check the checklist itself. A ticked box, a copied status, or a broad claim that
"all gates passed" is not evidence. Each item must name the artifact, SHA, and
observation that supports it.

## UI Finding Rule

For any UI behavior finding, cite the affected journey scenario and/or the numbered
`frontend-ux` rule (`R1`–`R7`) that is violated. Include a DOM or accessibility-tree
observation, a relevant selector/AX node, and the state transition that proves the
claim. A vision-only finding without DOM confirmation is **unverified**: return it
as unverified rather than as a defect. Re-measure visual quantities with computed
styles or bounding rectangles; never copy numbers from an image. This rule applies
equally to findings raised by the implementer, a delegated reviewer, or a human.

## Review and Merge Mechanics

1. The delegated review is POSTED as a PR comment. Include the independent
   reviewer's identity/role, reviewed head SHA, criterion-by-criterion evidence,
   commands and exit codes, and unresolved asks. A review request without a posted
   comment is incomplete.
2. If any criterion fails, call
   `kanban_request_changes(reason="<concrete required changes and evidence>")`.
   The reason names the failed criterion, the observed failure, and the required
   repair; vague "please fix" feedback is not actionable. Do not merge in parallel
   with a pending change request.
3. If the work is not authored by the current reviewer and the acceptance contract
   is satisfied, obtain the delegated review. On approval, the reviewer's verdict
   is a handoff **to the planner** — the reviewer states the PR is ready-to-merge
   and does not merge. The planner verifies the card's `## Merge criteria` (PR
   open && CI green at head && verdict posted && clean mergeable; where the card
   body states `no review routed`, the planner decides from that stated fact,
   never from the absence of a reviewer on the board), then rebases the branch
   onto the current base when required, waits for CI on the resulting exact head,
   and re-runs the review evidence needed after the update.
4. Merge with rebase only (`gh pr merge <N> --rebase`); never use a merge commit
   and never use squash. Assert the resulting PR state and verify the paths/content
   on the default branch; a zero exit code alone is not proof that GitHub accepted
   the merge. Do not merge red or merge an unevaluated head. The planner merges:
   the reviewer stops at the ready-to-merge statement, and the merge step is a
   card acceptance item (`planner merges after verdict`), so a PR that stays open
   with a posted verdict leaves the owning card incomplete.
5. After the merge is verified, call `kanban_complete` with a structured `summary`
   and `metadata` (PR number, reviewed head SHA, landed base SHA, checks, evidence,
   and any declared waivers). Include `workflows_change_approved` when applicable
   and name the R1/R2/R3 path if CI was red. If the task is waiting for a delegated
   review, use `kanban_request_review` rather than completing it yourself.

## Pitfalls

- **A review-of-a-PR card completes with `metadata.published_pr` set to the reviewed
  PR's exact URL** (`https://github.com/OWNER/REPO/pull/N`) — not the number, not a
  comment id. The acceptance checker enforces this mechanically and its refusal reads
  as an acceptance failure, not a metadata hint; one review card (`t_99613998`)
  burned worker cycles twice on the shape in one night before it was understood —
  the gate re-fires on every retry, so the refusal cost doubles per card. Set it
  in the same `metadata` dict as the reviewed head SHA. A card
  that reviewed a PR it did not open still names that PR: the field means "the PR
  this card's evidence is about", not "a PR this card created".
- A green branch badge can belong to a previous SHA; resolve checks by `headRefOid`.
- A PR comment written by the author is evidence, not an independent review. The
  reviewer must state who performed the review.
- A screenshot can hallucinate text, geometry, and numbers; DOM/AX confirmation is
  required before a UI finding counts.
- A local `hpipe check` run is advisory. CI and branch protection are the authority.
- `PIPELINE_GUARD_DISABLE=1` is an emergency bypass, not a normal test environment.
- A missing check is not a passing check. Distinguish a check that never ran from a
  pending check using the workflow trigger and job conditions.
- Rebase-merge replays commits; verify the landed paths and default-branch SHA rather
  than assuming the reviewed branch tip became the merge commit.
- Never quietly widen scope, repair implementation code during review, or tick an
  acceptance criterion whose evidence you did not reproduce.

## Verification

Record the following in the PR comment and final task metadata: target task id; PR
number; reviewed head SHA; base branch; every applicable C1 check with conclusion;
commands run and their exit codes; each acceptance criterion mapped to evidence;
G-E2 values compared; G-E3 approval state; R-O4 disclosure; UI findings with
journey/rule and DOM confirmation or an explicit unverified label; the selected
R1/R2/R3 path; reviewer identity; the explicit ready-to-merge statement, CI green
at head; the fallback used when no review is routed (taken from the card body,
not the absence of a reviewer); and, after merge, the landed default-branch SHA
and changed-path proof. The review is complete only when these facts can be
reproduced by another reader from the PR and repository, not merely by the
implementer's summary.
