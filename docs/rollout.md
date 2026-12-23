---
doc_id: rollout
kind: feature
title: "Rollout and rollback"
status: current
covers:
  - src/agentic_pipeline/worktrees.py
  - src/agentic_pipeline/capabilities.py
file_hashes:
  - 98a19009802a src/agentic_pipeline/capabilities.py
  - 92715ba1f853 src/agentic_pipeline/worktrees.py
fingerprint: sha256:278ab6b0f102eb29a21272a5e806ee143a6eb950e9d5b28067dd33e8ca94dd3a
---

# Rollout and rollback

Staged rollout of the portable lifecycle across harnesses. Check what each
harness actually supports first:

```bash
apipe capabilities           # or --json; reads the table in portable-lifecycle-contract.md
```

Only a harness/capability reported `supported` may be relied on. `unverified`
means no evidence yet and `unsupported` means the boundary is not provided;
both fail closed.

Status marks: **verified** has deterministic test evidence in the repo;
**untested** has not been exercised end to end.

## Stages

1. **Disposable repo, deterministic only (verified).** Run the shared tests
   (`uv run pytest -q`; Linux CI is authoritative) and
   `apipe check --all` on the target repository.
2. **Install gates and CI (verified for generation, untested per repo).**
   `apipe init --repo .`, edit `.apipe/pipeline.yaml`, then
   `apipe ci-template --repo .`. Review the generated workflow before commit.
3. **Controller and board on a scratch database (verified by unit tests,
   untested with a real team).** `apipe board --init-db <scratch.db>`; see
   `docs/board.md`.
4. **One harness, disposable end-to-end lifecycle (untested).** Intake through
   delegated implementation, exact-head CI, independent review and
   board-visible completion, per "Required conformance evidence" in the
   contract. No harness has a recorded run of this yet.
5. **Second and third harness (untested).** Repeat stage 4 only for harnesses
   whose relevant capabilities are `supported`.
6. **Production repositories (untested).** One repository at a time, with the
   gates in report mode before enforcing.

Do not advance a stage while a required check is red on the exact head SHA.

## Rollback

- **Gates / CI:** revert the commit that changed `.apipe/pipeline.yaml` and
  the generated `.github/workflows/pipeline.yml` together (regenerate with
  `apipe ci-template --repo .`; never hand-edit). Untested on a live repo.
- **Board:** stop the process; the database is unchanged by stopping. To roll
  back data, restore a copy of the controller database taken before the stage.
  The pipeline takes no automatic backup.
- **Harness delegation:** stop using the harness for delegated runs; work held
  by the controller stays held and is recovered through the controller
  (contract: "Durable waits and recovery"). Untested end to end.
- **Skills/plugins in profiles:** revert the repo change and re-run the sync
  described in the README; installed copies are output, never edited by hand.

## Worktree hygiene

```bash
apipe worktrees [--repo PATH] [--base main] [--no-fetch] [--prune] [--json]
```

Lists every non-main worktree of the repo (also when run from inside one) with
branch, head and a status: `merged`, `no commits yet`,
`dirty` (uncommitted or untracked changes; wins over merged), `prunable` (git
reports the directory gone), `unreadable` or `active`. `--prune` removes only `merged` and
`prunable` ones with `git worktree remove` (never `--force`), then
`git branch -d`; a refused branch delete is reported and the branch kept. The
main checkout, dirty or active worktrees and the current working directory are
never touched. Worktrees nested inside another worktree are reported as warnings.

A worktree stopped in the middle of a rebase, `git am`, bisect, merge,
cherry-pick or revert is kept (`active`, or `dirty`), and its line names the
operation. When something about a worktree cannot be read (for example a broken
index, or a path that is not UTF-8), it is listed as `unreadable` with the
reason and kept, and the other worktrees are listed as usual.

Without `--prune`, the one side effect is `git fetch origin <base>`; `--no-fetch`
skips it.

A fresh branch and a fast-forwarded one both have their head in `origin/<base>`,
so the branch's reflog decides. The branch is `merged` when its head is in
`origin/<base>` and holds a commit made on this branch (commit, cherry-pick,
revert, am, merge commit or a rebase that replayed commits) since the branch was
last created or reset. It is also `merged` when `gh pr view` says the PR is
merged, the local head is the PR's head or an ancestor of it, and the branch has
such a commit, sits on the PR's head, or has a head that is not in
`origin/<base>` (a squash merge); a missing `gh` counts as unknown. A merged PR
that does not hold the local head is an older one with the same branch name: the
state is what the branch itself shows, and the listing says so. This also keeps
a branch that is behind a PR head which was never fetched. Otherwise a head in `origin/<base>` is `no commits yet`: it is kept,
and the listing says why. That includes a merged branch whose reflog is off or
expired, or whose commits were made elsewhere, when `gh` cannot confirm it;
remove such a worktree yourself with `git worktree remove`. A detached worktree
is `merged` when its head is a proper ancestor of `origin/<base>`.

For a prunable entry whose directory is gone, if
`git worktree remove` fails, `--prune` falls back to `git worktree prune`,
which drops every worktree entry whose directory is missing, not only the
listed ones.
