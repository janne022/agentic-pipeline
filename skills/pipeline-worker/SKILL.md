---
name: pipeline-worker
description: "Use when implementing a kanban task in any repo."
version: 0.1.0
author: Janne (janne022), Hermes Agent
license: MIT
platforms: [linux, macos, windows]
metadata:
  hermes:
    tags: [Implementation, Kanban, TDD, CI, Pull Request]
    related_skills: [gatekeeper]
---

# Pipeline Worker Skill

Implement one bounded kanban card in any repository and leave a reviewable,
CI-bound PR. The repository's instructions and manifest define what to build; this
skill defines the safe path from task body to evidence. `frontend-ux` extends this
for UI work and never replaces it.

## When to Use

**Use when implementing a kanban task in any repo. Branch, TDD, gates, PR, evidence.**

- A card names behavior, exclusions, acceptance criteria, and a repository contract.
- A change must be developed test-first and delivered through a pull request.
- Local gates need an advisory run before CI and delegated review.

Do not use this skill to widen the card, redesign a public contract silently, merge
your own PR, or claim completion from a local run.

## Prerequisites

- Read the card with `kanban_show`; acceptance criteria and exclusions in the BODY
  are the execution contract.
- Read repository instructions (`AGENTS.md`, contributing docs) and
  `.hermes/pipeline.yaml` if present. A missing manifest means default gates only.
- Use `terminal` for Git, test, gate, GitHub, and package-manager commands; use
  `read_file`, `search_files`, and `write_file` for repository work. Keep commands
  explicit and record actual output.
- `test-driven-development` supplies the red-green-refactor discipline. Load it and
  follow its procedure; do not reproduce it here.
- `kanban_request_review` delegates independent review to `qa-judge`; the task's
  `completion_contract` binds the exact head to repository CI.

## How to Run

1. Orient from the card and repository, then create one task branch, and run the
   dependency pre-flight before the first code commit.
2. Add a failing behavior test, implement the minimum, and refactor while green.
3. Run the manifest ladder locally, open a PR with the required checklist and
   evidence, and wait for exact-head CI.
4. Delegate review and use the structured evidence transition. Never complete or
   merge from an unverified claim.

The sequence is complete only when the PR head, CI conclusion, review state, and
completion metadata agree.

## Implement and Prove

### 1. Branch per task; PR is the only delivery path

Before editing, verify the checkout is clean and create a branch containing the
kanban task id, for example `kanban/<task-id>-<slug>`. Never commit or push to the
default branch. A feature branch may be pushed only to its own remote ref; the PR is
the vehicle for delivery. If a repository has no remote, stop and report that
capability rather than pretending a PR exists.

**Dependency pre-flight — run this before the first code commit.** If this task
would add a dependency that is not already declared in the repository
(`pyproject.toml`/`uv.lock` for Python, `package.json`/`pnpm-lock.yaml` for npm —
this gate is frontend as much as backend), stop: do not choose, and do not start
the feature. Surface the route question to the planner/Janne and wait for the
answer to land in the card body. The routes are `package` and
`self_implemented` — those exact values match the record schema in
`.hermes/deps/<slug>.json`, whose `popularity.state` is one of `popular`,
`below-threshold`, `unverified` (see intake step 1b); a card whose body already
records a settled route does not re-ask (a retry re-reads the card, it does not
interrupt Janne again). If the card names no route and no record exists, that is
the stop condition, not an invitation to pick a sensible default. Toolchain
defaults live in the manifest's `conventions:` block — report a missing block
instead of inventing a toolchain.

Re-read the card and acceptance criteria before each substantial change. If an
acceptance item is ambiguous, comment the exact question and stop. If the requested
change would alter a schema, public API, or contract outside the card boundary,
report it for an orchestrator decision; do not quietly broaden the work.

Decide here whether the change is one PR or a stack of layers, and settle it before
typing: the Stack section below is the decision procedure, and it is much cheaper to
apply before the files exist than to retrofit afterwards.

### 2. Test-first vertical slice

Load `test-driven-development` and follow red → green → refactor:

- **Red:** add one focused test that names the requested behavior and run it to
  observe the intended failure. A test that was never observed failing is not a
  red step.
- **Green:** implement the smallest change that makes the test pass. Avoid stubs,
  skipped tests, unfinished-work markers, empty implementations, and deleted tests.
- **Refactor:** clean the code and rerun the focused test plus the relevant suite.
  Refactoring must keep the test green.

Stay inside the card's paths and behavior. New dependencies require the repository's
supply-chain policy and explicit review; do not add one just to make a local test
pass. If the work is blocked by a missing credential or an external service, report
the blocker instead of weakening the test.

### 3. Run the local advisory ladder

Use the repository's installed `hpipe` when available:

```text
hpipe check
```

Run it from the task workspace, after committing the change or otherwise ensuring
the diff is the one you intend to review. The canonical ladder is:

`g0-laziness` -> `secrets` -> `db-guard` -> `pr-checklist` -> `supply-chain` -> `decision-citation` -> `lint` -> `typecheck` -> `unit` -> `build` -> `contract-drift` -> `contract-orphans` -> `e2e`

Generic checks are the first six. Declared checks run only when the manifest
configures them; do not fabricate a command for an absent gate. Record every gate's
result and the exact command. A violation is printed as
`GATE:<rule>:<path>:<line>: <evidence>`; preserve the full line and exit code.

`hpipe check` exit codes are `0` pass, `1` violation, and `2` config error. Fix a
real violation, correct the manifest or invocation when configuration is wrong, and
re-run. A skipped optional gate must be reported as skipped, never as passed.

Local results are advisory and are never completion evidence: they are trivially
forgeable. CI is the authority. The local run is included to catch failures early
and to show reviewers what was attempted, not to replace the required checks.

### 4. Open a PR with a verifiable checklist

Push only the feature branch and open a PR against the repository's default branch.
The PR body must contain these exact headings:

```markdown
## Requirements
- [ ] <requirement mapped to the card>

## Acceptance
- [ ] <criterion and the check that settles it>

## Gate evidence
- `hpipe check` → exit <code> (advisory local run; CI is authoritative)
- <additional command> → exit <code>
- Required CI: <check names> on <head SHA>
```

The `pr-checklist` gate checks the `## Requirements` and `## Acceptance` headings;
copy the headings exactly, even if a subheading supplies extra detail. Link the
issue/card, name the base and head revisions, and list the changed behavior and
known limitations. Attach the command output or a durable PR comment for evidence;
do not claim a run you did not execute.

### 5. Wait for CI; recover forward, never around

A task with `completion_contract: <OWNER>/<REPO>` is not complete until the required
repository checks are successful on the exact PR head. While waiting, call
`kanban_heartbeat(note="waiting for CI on <sha>")` at least hourly. A local green
badge, an earlier head, or a green aggregate is stale evidence.

If CI is red, use the recovery paths in order:

- **R1 — fix forward (preferred):** keep the same branch, add a normal fix commit,
  and wait for CI on the new head. Never force-push an already evaluated head; it
  invalidates the SHA-bound evidence. Do not weaken or delete a test to get green.
- **R2 — one infrastructure re-run:** if the failure is demonstrably a runner,
  network, or flaky external-service failure, re-run the failed job once. A second
  red is a real failure: return to R1. Do not use repeated re-runs to hide a defect.
- **R3 — dead end:** close the PR without merging, leave the task incomplete, and
  create a fresh task with a new branch. Preserve the failed run and its reason.

Never force-complete red work, never merge red, and never edit CI or gate configuration to
manufacture a pass. A workflow or manifest-gates change requires the repository's
explicit approval and a new exact-head CI run. These prohibitions apply to every
worker, including an implementer who believes the change is urgent.

### 6. Delegate review and hand off evidence

When the exact head is green, request independent review:

```text
kanban_request_review(
  summary="Implemented <behavior>; local hpipe exit <code>; exact-head CI green.",
  metadata={
    "pr": <number>,
    "head_sha": "<full SHA>",
    "contract": "<OWNER>/<REPO>",
    "checks": ["<required check>", "..."],
    "local_gate_evidence": "hpipe check → <code>"
  },
  reviewer="qa-judge"
)
```

The reviewer must post the delegated review as a PR comment and rebase-merge after
approval. Do not merge your own branch, squash it, or mark the card complete before
that review and the contract are both satisfied. If review requests changes, fix
forward on the same branch, rerun the affected tests and exact-head CI, and request
review again with the new SHA.

For a final completion handoff, retain the evidence block exactly as a metadata
object with the C4 triple:

```json
{"pr": <n>, "head_sha": <sha>, "contract": "<OWNER>/<REPO>"}
```

Include the PR URL, check names/conclusions, local exit code, and changed paths as
additional metadata when available. The triple is an auditable claim checked against
the contract; it is not permission to bypass CI. A `local-only` task may use the
same PR fields when it has a PR, but it has no repository CI contract.

### Scope is the WRITE TARGET, never a metadata field

A card's `completion_contract` is a **claim about where its work lands, and it is
routinely mislabelled**. `local-only` appears on cards that plainly ship to a
janne-owned repo. Do not classify scope from the contract, a title, or a keyword
match. Classify it from where the card WRITES:

```bash
grep -oE 'janne022/[a-z-]+'          <<<"$body"   # repo the card names
grep -oE '/home/hermes/[^\s`)>,]+'    <<<"$body"   # absolute write targets
```

Then check `workspace_kind` / `workspace_path`. A card with `workspace_kind=dir`
and `workspace_path=/home/hermes/projects/hermes-pipeline` is in scope whatever
its contract says. Park a card as out-of-scope only when the write target, the
workspace, and the contract all agree it is external — and the live hermes-agent
install is always external: it is the tree the gateway executes from, so changes
go to a worktree and a PR, never a commit in place.

**Every bulk state change gets a per-item verification pass before you report it.**
"Blocked 14 cards" and "correctly blocked 14 cards" are different claims, and only
the first is verified by the exit code. Re-read each item's body against the rule
above *before* the change goes down, not after janne asks why. A wrong reason
written into a card is worse than no change, because the next reader trusts it.

## Attach the PR in the completion contract, as the LAST step

`completion_contract` is the link the whole delivery chain hangs off. Set it to the PR
URL on **every** card that produces a PR, and make attaching it the **final** step of
the work — after the fix is pushed, never as a plan stated at the start.

```bash
# AT CREATION (the supported path -- only `create` accepts the flag):
hermes kanban create "<title>" --completion-contract "https://github.com/janne022/<repo>/pull/<n>"

# AFTER the PR exists: there is NO supported setter. `hermes kanban edit` has no
# --completion-contract (verified against main 2026-09-27: `grep completion_contract`
# in hermes_cli/kanban.py binds it only from args.completion_contract, which `create`
# populates and `edit` does not). Open the PR at or immediately after card creation --
# do not create a card with an empty or local-only contract and plan to attach the
# number later. A card with no PR-shaped contract is invisible to the delivery gate.
```

Why last: a contract pointing at a PR that does not exist yet, or at the pre-fix head,
makes every downstream reader certify the wrong tree. Push first, read the number back
from `gh pr view --json url`, then set it.

**`done` on the card is the merge trigger.** `~/.hermes/scripts/merge-on-done.py` polls
done cards with a PR-shaped contract and merges — but ONLY when it can measure all of:
mergeable at the current head, a delegated review comment **that names the current head
sha** and whose verdict is approval, and CI green **at that exact head**. It refuses
otherwise and says which predicate failed. Dry run by default; `--apply` to merge.

Three things that make a naive version dangerous, all measured here:

- **Author identity cannot prove delegation.** Every agent posts through janne's own
  token, so PR #34 had 3 comments all authored by `janne022` and 0 formal reviews.
  Identify a review by a verdict marker in its **headline**, never by author.
- **Never substring-match `APPROVE`.** PR #31's review headline read *"round 1:
  changes requested"*, it listed two verified blocking defects, and its body still
  contained the word APPROVE. A vocabulary test would have merged it.
- **`tasks.result` is empty on every done card.** A done card is not evidence. Do not
  gate a merge on it, and do not read `done` as proof the work landed.

## Stack

A large feature ships as an ordered chain of PRs, each one a layer a reviewer can
read without reading the layers above it. The tool is `gh stack` (`gh extension
install github/gh-stack`); load the `gh-stack` skill for the full command surface.

**Create the stack BEFORE writing the files.** Split a finished 2000-line diff
afterwards and the layers are fiction; the reviewer is back to one big diff and
every layer re-conflicts. Retrofitted stacks cost more review than they save.

```text
gh stack init <bottom-branch>     # create the stack, check out its branch
gh stack add <next-layer>         # one concern per layer, bottom to top
gh stack submit --auto            # push every branch, open one PR per layer
gh stack view --json              # confirm the chain
```

The rules that decide the layers:

- **One concern per layer.** A layer mixing two concerns is two layers. A layer
  that is trivially small dilutes review — fold it into its neighbour.
- **Bottom = infrastructure, contracts, schema. Top = UI and consumers.** The
  order is a read order: a reviewer must be able to read a layer without reading
  anything above it.
- **Separate stacks for genuinely parallel work.** Stacks are strictly linear —
  one parent, at most one child. Two stacks never rebase on each other, so
  parallel work belongs in parallel stacks, never forced into one chain.
- **Every layer is its own kanban card**, with its own acceptance criteria, its
  own `parents` edge and its own review. A stack is how a decomposition reaches
  GitHub; it is never a substitute for decomposing.
- **Merge with `gh stack merge <n> --yes`, never `gh pr merge`.** `gh pr merge`
  cannot merge a stack. The bottom-up order is the point: a stack merged from the
  bottom never accumulates a mid-stack conflict on a large diff. Merging is the
  planner's call, not the implementer's.

### When not to stack

Stay **one PR** unless both are true: the change spans **≥3 distinct concerns**
(concern = a behavior or a contract, not a file), and **at least one concern is
usable on its own** — a reviewer could approve that layer without the others
present. A cohesive fix, a single bug, one schema with its consumers in one
coherent change, or anything under three concerns stays one PR: never split a
change a reviewer can hold in one sitting, and never open a stack for a single
layer. A stack that is not linearly dependent on itself is not a stack; use
separate branches and separate PRs instead.

### Two corrections to the `gh-stack` skill, measured in this repo

Both were found by running the tool, and both contradict the `gh-stack` skill's
own text, so trust these over it:

- `gh stack init` takes **no `--remote` flag** (`unknown flag: --remote`). It reads
  the `remote.pushDefault` config and nothing else, so set
  `git config remote.pushDefault origin` once per clone. Every other
  network-touching command (`push`, `submit`, `sync`, `rebase`, `link`) does take
  `--remote`.
- `gh stack add <name>` **with an explicit name is non-interactive** and prints
  `Created and checked out branch`. Only bare `gh stack add` prompts for a name and
  fails when piped.

## Pitfalls

- Never push to `main`, `master`, or another default branch, even for a one-line fix.
- A red test that was not run is not TDD evidence; a skipped test is not a passing
  test. Do not delete, weaken, or comment out a test to make a run green.
- `hpipe check` exit `2` means configuration is wrong, not that the implementation
  is clean. Distinguish a violation from a malformed manifest.
- Local checks are advisory. CI, branch protection, and the exact head are the
  authority; never copy a local result into completion evidence as if it were CI.
- A branch can be green at an old SHA after a force-push. Preserve the reviewed
  SHA and wait for the new run.
- Do not ask the planner to merge silently, use a merge commit, or treat a zero
  exit from `gh` as proof that GitHub accepted the merge.
- An unfinished-work marker, stub, skipped test, or empty body is incomplete, even
  if the code imports. Fix it or report the blocker.
- Keep local gate evidence attached to the PR, but do not put secrets, tokens, or
  raw credentials in task metadata or a PR comment.

## Verification

Before requesting review, confirm all of the following from actual output:

- the branch is `kanban/<task-id>-...` and no default-branch push was attempted;
- the focused test was observed failing, then passing, and the relevant suite is
  green;
- `hpipe check` was run with its actual exit code and every violation line preserved;
- the PR body contains `## Requirements`, `## Acceptance`, and gate evidence;
- required CI checks are successful on the full current head SHA, with the check
  names and conclusions recorded;
- the handoff metadata has `{"pr": <n>, "head_sha": <sha>, "contract":
  "<OWNER>/<REPO>"}` and the task requests `reviewer="qa-judge"`.

If any item is unknown, the task is not ready for review. Do not mark it complete.
